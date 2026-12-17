"""The single git env wrapper (issue #362, PR 1b).

Every git child process, whether started by GitPython (``repo.git.*``,
``Repo.clone_from``, ``Git(...)``) or by ``subprocess``, gets its environment
from :func:`git_env`.

GitPython cannot remove variables itself: ``Git.execute`` always starts from
``os.environ.copy()`` and ``update()``s the per-call ``env`` over it, so
``AZURE_DEVOPS_TOKEN``, ``GIT_ASKPASS`` or ``SSH_AUTH_SOCK`` would reach every
child. The one place the final merged mapping is visible is the module-level
``git.cmd.safer_popen`` it calls to spawn the process, so
:func:`install_git_env_hook` wraps that and replaces ``env`` with the full
:func:`git_env` result (built by ``identity.env_policy.build_child_env``).
"""

import logging
import os
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..identity.credential_wire import ENV_NONCE, ENV_SOCKET, HELPER_MODULE
from ..identity.env_policy import SIGNING_SUBCOMMANDS, build_child_env
from ..identity.policy import is_strict
from ..identity.ssh_signing import ssh_signing_format
from ..utils.git_import import git as _gitpython
from ._git_exe import pin_git_argv
from .hook_env import (
    hook_path_env,
    repo_hook_prefixes,
    strip_server_activation,
)

logger = logging.getLogger(__name__)

__all__ = [
    "HOOK_SUBCOMMANDS",
    "NETWORK_SUBCOMMANDS",
    "git_env",
    "git_subcommand",
    "install_git_env_hook",
    "injected_helper_entries",
]

NETWORK_SUBCOMMANDS = frozenset(
    {"fetch", "pull", "push", "clone", "submodule", "ls-remote"}
)

# Subcommands that run user hooks (pre-push, pre-merge-commit, pre-rebase, ...);
# ``pull`` runs merge or rebase. Commit-creating ones are covered by their own call.
HOOK_SUBCOMMANDS = frozenset({"push", "merge", "rebase", "cherry-pick", "pull"})

# Absolute dir holding ``mcp_server_git``: the helper runs in the repo's cwd, where
# a relative PYTHONPATH (``src``) would not resolve.
_PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])
_VALUE_OPTIONS = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace"})
_REFUSING_SSH = (
    "echo 'mcp-git: SSH transport is disabled (strict identity mode)' >&2; exit 1 #"
)
_HOOK_MARK = "_mcp_git_env_hook"


def git_subcommand(command: Any) -> str | None:
    """The git subcommand of an argv (``git -c k=v fetch ...`` gives ``fetch``)."""
    if not isinstance(command, Sequence) or isinstance(command, str):
        return None
    args = iter(str(a) for a in command[1:])
    for arg in args:
        if arg in _VALUE_OPTIONS:
            next(args, None)
        elif not arg.startswith("-"):
            return arg
    return None


def injected_helper_entries(env: Mapping[str, str]) -> list[tuple[str, str]]:
    """Config entries that install the per-call socket credential helper.

    Only a call that carries a grant (socket path + nonce in *env*, set by
    ``credential_grant``) gets them: the ``credential.helper=`` reset, then the
    helper. ``-P`` keeps the repo's cwd off the helper's ``sys.path`` and the
    absolute ``PYTHONPATH`` prefix keeps the package importable from it. The
    helper holds no token: it asks the server, which checks the nonce and the
    requested host/path.
    """
    if not (env.get(ENV_SOCKET) and env.get(ENV_NONCE)):
        return []
    helper = (
        f"!PYTHONPATH={shlex.quote(_PACKAGE_ROOT)}${{PYTHONPATH:+:$PYTHONPATH}} "
        f"{shlex.quote(sys.executable)} -P -m {HELPER_MODULE}"
    )
    return [("credential.helper", ""), ("credential.helper", helper)]


def _network_entries(env: Mapping[str, str], strict: bool) -> list[tuple[str, str]]:
    helper = injected_helper_entries(env)
    if not (strict or helper):
        return []  # non-strict, unmapped: system helpers keep working
    entries = helper or [("credential.helper", "")]
    entries.append(("core.askPass", ""))
    entries.append(("credential.useHttpPath", "true"))
    if strict:
        entries += [("protocol.ssh.allow", "never"), ("protocol.git.allow", "never")]
    return entries


def _append_config(env: dict[str, str], entries: list[tuple[str, str]]) -> None:
    try:
        start = int(env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        start = 0
    for offset, (key, value) in enumerate(entries):
        env[f"GIT_CONFIG_KEY_{start + offset}"] = key
        env[f"GIT_CONFIG_VALUE_{start + offset}"] = value
    env["GIT_CONFIG_COUNT"] = str(start + len(entries))


def _global_options(command: Any, cwd: Any) -> tuple[str, str | None]:
    """Repo dir and ``-c gpg.format`` override (last wins) of an argv.

    The dir is *cwd* (else the process cwd, which the child inherits) with any
    leading ``-C`` options applied, relative ones included.
    """
    path = os.fspath(cwd) if cwd else os.getcwd()
    fmt: str | None = None
    if isinstance(command, Sequence) and not isinstance(command, str):
        args = iter(str(a) for a in command[1:])
        for arg in args:
            if arg == "-C":
                path = os.path.join(path, next(args, "."))
            elif arg == "-c":
                key, _, value = next(args, "").partition("=")
                if key.lower() == "gpg.format":
                    fmt = value
            elif arg in _VALUE_OPTIONS:
                next(args, None)
            elif not arg.startswith("-"):
                break
    return os.path.abspath(path), fmt


def _keeps_ssh_socket(sub: str | None, command: Any, cwd: Any) -> bool:
    """Signing subcommand whose effective gpg.format (``-c`` or repo config) is ssh."""
    if sub not in SIGNING_SUBCOMMANDS:
        return False
    path, fmt = _global_options(command, cwd)
    return fmt == "ssh" if fmt is not None else ssh_signing_format(path)


def git_env(
    command: Any = None,
    base: Mapping[str, str] | None = None,
    *,
    extra: Mapping[str, str] | None = None,
    cwd: Any = None,
) -> dict[str, str]:
    """Full child env for a git invocation (never merged over ``os.environ``).

    *command* is the argv (or None for a non-network call). Network
    subcommands also get ``GIT_TERMINAL_PROMPT=0``, the credential-helper
    reset plus injected helper, and (strict mode) the SSH refusals.
    ``SSH_AUTH_SOCK`` survives only for a signing subcommand in a repo (from
    *cwd* and ``-C``) with ``gpg.format=ssh``; undeterminable means dropped.
    """
    sub = git_subcommand(command)
    env = build_child_env(
        base, signing=_keeps_ssh_socket(sub, command, cwd), extra=extra
    )
    if sub in HOOK_SUBCOMMANDS:  # hooks need the repo's tool PATH (#388, #389)
        root, _ = _global_options(command, cwd)
        env = strip_server_activation(env)  # #396
        env.update(hook_path_env(repo_hook_prefixes(root), env.get("PATH", "")))
    if sub not in NETWORK_SUBCOMMANDS:
        return env
    strict = is_strict()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if strict:
        env["GIT_SSH_COMMAND"] = _REFUSING_SSH
    _append_config(env, _network_entries(env, strict))
    return env


def install_git_env_hook() -> None:
    """Make every GitPython child use :func:`git_env` (idempotent)."""
    cmd = getattr(_gitpython, "cmd", None)
    original = getattr(cmd, "safer_popen", None)
    if cmd is None or original is None or getattr(original, _HOOK_MARK, False):
        return

    def popen(
        command: Any, *args: Any, env: Mapping[str, str] | None = None, **kw: Any
    ):
        child_env = git_env(command, env, cwd=kw.get("cwd"))
        # The child env may carry a repo-controlled PATH prefix (#388): never
        # let it pick the git binary.
        return original(pin_git_argv(command), *args, env=child_env, **kw)

    setattr(popen, _HOOK_MARK, True)
    cmd.safer_popen = popen


install_git_env_hook()
