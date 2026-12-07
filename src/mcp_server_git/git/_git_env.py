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
from collections.abc import Mapping, Sequence
from typing import Any

from ..identity.env_policy import SIGNING_SUBCOMMANDS, build_child_env
from ..identity.policy import is_strict
from ..utils.git_import import git as _gitpython

logger = logging.getLogger(__name__)

__all__ = [
    "NETWORK_SUBCOMMANDS",
    "TOKEN_ENV_VAR",
    "TOKEN_HELPER_VALUE",
    "git_env",
    "git_subcommand",
    "install_git_env_hook",
    "injected_helper_entries",
]

TOKEN_ENV_VAR = "MCP_GIT_PUSH_TOKEN"
TOKEN_HELPER_VALUE = (
    '!f() { echo username=x-access-token; echo "password=$' + TOKEN_ENV_VAR + '"; }; f'
)
NETWORK_SUBCOMMANDS = frozenset(
    {"fetch", "pull", "push", "clone", "submodule", "ls-remote"}
)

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
    """HOOK: config entries that install the per-call credential helper.

    PART 1: the one-shot env-token helper when the call carries
    ``MCP_GIT_PUSH_TOKEN``, scoped to github.com so the token cannot follow a
    redirect or submodule to another host. PART 2 replaces this body with the
    socket credential helper (``--socket <path> <nonce>``).
    """
    if not env.get(TOKEN_ENV_VAR):
        return []
    return [("credential.https://github.com.helper", TOKEN_HELPER_VALUE)]


def _network_entries(env: Mapping[str, str], strict: bool) -> list[tuple[str, str]]:
    helper = injected_helper_entries(env)
    if not (strict or helper):
        return []  # non-strict, unmapped: system helpers keep working
    entries = [("credential.helper", ""), ("core.askPass", "")]
    entries += helper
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


def git_env(
    command: Any = None,
    base: Mapping[str, str] | None = None,
    *,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Full child env for a git invocation (never merged over ``os.environ``).

    *command* is the argv (or None for a non-network call). Network
    subcommands also get ``GIT_TERMINAL_PROMPT=0``, the credential-helper
    reset plus injected helper, and (strict mode) the SSH refusals.
    """
    sub = git_subcommand(command)
    env = build_child_env(base, signing=sub in SIGNING_SUBCOMMANDS, extra=extra)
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
        return original(command, *args, env=git_env(command, env), **kw)

    setattr(popen, _HOOK_MARK, True)
    cmd.safer_popen = popen


install_git_env_hook()
