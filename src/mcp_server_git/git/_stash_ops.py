"""Stash operations for MCP Git Server."""

import logging
import re
import subprocess

from ..identity.env_policy import build_child_env
from ..utils.git_import import Repo
from ..utils.tool_failure import fail
from ._protected_paths import gated_call

logger = logging.getLogger(__name__)

__all__ = [
    "git_stash_list",
    "git_stash_push",
    "git_stash_pop",
    "git_stash_drop",
]

# Git environment variables that can interfere with worktree stash operations.
# Stripping these lets git auto-detect the repo from the working directory,
# which matches what a plain shell `git stash` does.
_GIT_ENV_KEYS = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
)

_STASH_ID_RE = re.compile(r"^stash@\{\d+\}$")


def _clean_git_env() -> dict[str, str]:
    """Child env without keys that confuse git in worktrees."""
    env = build_child_env()
    return {k: v for k, v in env.items() if k not in _GIT_ENV_KEYS}


def _run_git(args: list[str], cwd: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in *cwd* with a worktree-safe environment."""
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_clean_git_env(),
        capture_output=True,
        text=True,
    )


def git_stash_list(repo: Repo) -> str:
    """List all stashes"""
    try:
        if repo.working_dir is None:
            return fail("❌ Stash operation requires a non-bare repository")
        result = _run_git(["stash", "list"], cwd=repo.working_dir)
        if result.returncode != 0:
            return fail(
                f"❌ Stash list failed: {result.stderr.strip() or result.stdout.strip()}"
            )
        output = result.stdout.strip()
        if not output:
            return "No stashes found"
        return f"Stash list:\n{output}"
    except Exception as e:
        return fail(f"❌ Stash list error: {str(e)}")


def git_stash_push(
    repo: Repo, message: str | None = None, include_untracked: bool = False
) -> str:
    """Create a new stash.

    Uses subprocess rather than repo.git.stash() to avoid GitPython's GIT_DIR
    handling that causes exit-code-1 failures in git linked worktrees (#189).
    """
    try:
        if repo.working_dir is None:
            return fail("❌ Stash operation requires a non-bare repository")
        args = ["stash", "push"]
        if include_untracked:
            args.append("--include-untracked")
        if message:
            args.extend(["-m", message])

        result = _run_git(args, cwd=repo.working_dir)

        if result.returncode == 0:
            return "✅ Successfully created stash" + (f": {message}" if message else "")

        combined = result.stdout.strip() or result.stderr.strip()
        if result.returncode == 1 and "No local changes to save" in combined:
            return "ℹ️ No local changes to stash"

        error = result.stderr.strip() or result.stdout.strip()
        return fail(f"❌ Stash push failed: {error}")
    except Exception as e:
        return fail(f"❌ Stash push error: {str(e)}")


def _stash_paths(repo: Repo, stash_id: str | None) -> list[str]:
    """Paths a stash would restore (tracked changes and untracked files)."""
    cwd = str(repo.working_dir)
    ref = stash_id or "stash@{0}"
    shown = _run_git(["stash", "show", "--name-only", "--no-renames", "-z", ref], cwd)
    paths = shown.stdout.split("\0") if shown.returncode == 0 else []
    untracked = _run_git(["ls-tree", "-r", "--name-only", "-z", f"{ref}^3"], cwd)
    if untracked.returncode == 0:
        paths.extend(untracked.stdout.split("\0"))
    return [p for p in paths if p]


def git_stash_pop(repo: Repo, stash_id: str | None = None) -> str:
    """Apply and remove a stash"""
    if repo.working_dir is None or (stash_id and not _STASH_ID_RE.match(stash_id)):
        return _git_stash_pop(repo, stash_id)  # reports its own error
    return gated_call(
        repo,
        lambda: _stash_paths(repo, stash_id),
        lambda: _git_stash_pop(repo, stash_id),
    )


def _git_stash_pop(repo: Repo, stash_id: str | None) -> str:
    """Apply and remove a stash (after the protected-path check)."""
    try:
        if repo.working_dir is None:
            return fail("❌ Stash operation requires a non-bare repository")
        if stash_id and not _STASH_ID_RE.match(stash_id):
            return fail(
                f"❌ Invalid stash ID: {stash_id!r} (expected format: stash@{{N}})"
            )
        args = ["stash", "pop"]
        if stash_id:
            args.append(stash_id)

        result = _run_git(args, cwd=repo.working_dir)
        if result.returncode != 0:
            return fail(
                f"❌ Stash pop failed: {result.stderr.strip() or result.stdout.strip()}"
            )

        if stash_id:
            return f"✅ Successfully popped stash {stash_id}"
        return "✅ Successfully popped latest stash"
    except Exception as e:
        return fail(f"❌ Stash pop error: {str(e)}")


def git_stash_drop(repo: Repo, stash_id: str | None = None) -> str:
    """Remove a stash without applying it"""
    try:
        if repo.working_dir is None:
            return fail("❌ Stash operation requires a non-bare repository")
        if stash_id and not _STASH_ID_RE.match(stash_id):
            return fail(
                f"❌ Invalid stash ID: {stash_id!r} (expected format: stash@{{N}})"
            )
        args = ["stash", "drop"]
        if stash_id:
            args.append(stash_id)

        result = _run_git(args, cwd=repo.working_dir)
        if result.returncode != 0:
            return fail(
                f"❌ Stash drop failed: {result.stderr.strip() or result.stdout.strip()}"
            )

        if stash_id:
            return f"✅ Successfully dropped stash {stash_id}"
        return "✅ Successfully dropped latest stash"
    except Exception as e:
        return fail(f"❌ Stash drop error: {str(e)}")
