"""Run ``gh`` with the broker's identity token and nothing ambient (issue #362).

The token comes from ``broker.resolve`` for the checkout's ``origin`` slug and
is passed as ``GH_TOKEN``. ``GH_CONFIG_DIR`` points at a fresh empty temp dir
so ``hosts.yml`` cannot supply another login, and ``GITHUB_TOKEN`` and the
other server-scrub variables are dropped from the child env.
"""

import asyncio
import os
import subprocess
import tempfile

from ..identity.broker import resolve
from ..identity.env_policy import SERVER_SCRUB, build_child_env
from ..identity.merge_gate import refuse_gh_merge, refuse_gh_merge_configured
from ..identity.policy import is_strict
from ..identity.refusal import NO_AGENT_IDENTITY, IdentityRefused
from ..identity.resolve import slug_from_url
from ..utils.git_import import InvalidGitRepositoryError, NoSuchPathError, Repo

__all__ = ["_run_gh_command"]


def _target_for(repo_path: str) -> str | None:
    """``owner/repo`` of the checkout's ``origin`` remote, else None."""
    try:
        url = Repo(repo_path).remote("origin").url
    except (InvalidGitRepositoryError, NoSuchPathError, ValueError):
        return None
    return slug_from_url(url) if isinstance(url, str) else None


async def _gh_token(repo_path: str) -> str | None:
    """Broker token for the repo, or None to use gh's own auth (non-strict only).

    Strict mode and unusable identities raise ``IdentityRefused`` so no ``gh``
    process is spawned. With strict off and no identity or ``GITHUB_TOKEN``,
    gh keeps its ambient auth, as before the identity gate.
    """
    try:
        return (await resolve(_target_for(repo_path))).token
    except IdentityRefused as refusal:
        if is_strict() or refusal.code != NO_AGENT_IDENTITY:
            raise
        return None


def _spawn_gh(
    args: list[str], cwd: str, token: str | None
) -> subprocess.CompletedProcess[str]:
    """Run gh. With a token: GH_TOKEN only, a fresh empty GH_CONFIG_DIR."""
    with tempfile.TemporaryDirectory(prefix="mcp-git-gh-") as config_dir:
        base = None
        extra: dict[str, str] = {}
        if token is not None:
            base = {k: v for k, v in os.environ.items() if k not in SERVER_SCRUB}
            extra = {"GH_TOKEN": token, "GH_CONFIG_DIR": config_dir}
        return subprocess.run(
            ["gh", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=60,
            env=build_child_env(base, extra=extra),
        )


async def _run_gh_command(args: list[str], cwd: str) -> tuple[str, str, int]:
    """Run GitHub CLI command and return stdout, stderr, and return code.

    Raises:
        IdentityRefused: no usable identity (strict mode), or a merge on an
            oracle-gated repo -- before any spawn.
    """
    refuse_gh_merge_configured(args, _target_for(cwd))
    token = await _gh_token(cwd)
    await refuse_gh_merge(args, _target_for(cwd), token)
    try:
        result = await asyncio.to_thread(_spawn_gh, args, cwd, token)
        return result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired:
        return "", "Command timed out", 1
    except FileNotFoundError:
        return (
            "",
            "GitHub CLI (gh) not found. Please install it from https://cli.github.com/",
            1,
        )
    except Exception as e:
        return "", str(e), 1
