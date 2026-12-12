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


#: Longest a stash git command may run. ``git_stash_pop`` holds the repository
#: gate lock across ``stash apply``; a hung merge driver or filter must not hold
#: it forever. On expiry the child is killed and the call fails (returncode 124).
GIT_TIMEOUT_SECONDS = 120
_TIMED_OUT = 124


def _run_git(args: list[str], cwd: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in *cwd* with a worktree-safe environment."""
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:  # run() has already killed the child
        message = f"git {args[0]} timed out after {GIT_TIMEOUT_SECONDS}s and was killed"
        return subprocess.CompletedProcess(["git", *args], _TIMED_OUT, "", message)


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


def _stash_paths(repo: Repo, sha: str) -> list[str]:
    """Paths the stash commit *sha* would restore (tracked and untracked)."""
    cwd = str(repo.working_dir)
    shown = _run_git(["stash", "show", "--name-only", "--no-renames", "-z", sha], cwd)
    paths = shown.stdout.split("\0") if shown.returncode == 0 else []
    untracked = _run_git(["ls-tree", "-r", "--name-only", "-z", f"{sha}^3"], cwd)
    if untracked.returncode == 0:
        paths.extend(untracked.stdout.split("\0"))
    return [p for p in paths if p]


def _resolve_stash(repo: Repo, selector: str) -> str | None:
    """The commit SHA *selector* names right now, or None."""
    result = _run_git(
        ["rev-parse", "--verify", "--quiet", f"{selector}^{{commit}}"],
        cwd=str(repo.working_dir),
    )
    return result.stdout.strip() or None if result.returncode == 0 else None


def _pop_precheck_error(repo: Repo, stash_id: str | None) -> str | None:
    if repo.working_dir is None:
        return fail("❌ Stash operation requires a non-bare repository")
    if stash_id and not _STASH_ID_RE.match(stash_id):
        return fail(f"❌ Invalid stash ID: {stash_id!r} (expected format: stash@{{N}})")
    return None


def git_stash_pop(repo: Repo, stash_id: str | None = None) -> str:
    """Apply and remove a stash.

    The selector is resolved to a SHA once; that SHA is what is checked against
    the protected paths and what is applied, so a stash pushed or dropped
    meanwhile cannot change what lands.
    """
    if error := _pop_precheck_error(repo, stash_id):
        return error
    selector = stash_id or "stash@{0}"
    pinned: list[str] = []  # the SHA the check resolved, if any
    checked: list[bool] = []  # the check ran (it runs only when a rule applies)

    def paths() -> list[str]:
        checked.append(True)
        sha = _resolve_stash(repo, selector)
        if sha is None:
            return []  # run() reports the missing stash
        pinned.append(sha)
        return _stash_paths(repo, sha)

    def run() -> str:
        # After a check never resolve again: a stash pushed since was not checked.
        sha = pinned[0] if pinned else None
        if sha is None and not checked:
            sha = _resolve_stash(repo, selector)
        if sha is None:
            return fail(f"❌ Stash pop failed: no such stash {selector}")
        return _git_stash_pop(repo, stash_id, selector, sha)

    # check, apply and the conditional drop all run under the repo gate lock
    return gated_call(repo, paths, run)


def _git_stash_pop(repo: Repo, stash_id: str | None, selector: str, sha: str) -> str:
    """Apply the pinned stash *sha*, then drop *selector* if it still names it."""
    try:
        cwd = str(repo.working_dir)
        applied = _run_git(["stash", "apply", sha], cwd=cwd)
        if applied.returncode != 0:
            return fail(
                f"❌ Stash pop failed: {applied.stderr.strip() or applied.stdout.strip()}"
            )
        if _resolve_stash(repo, selector) != sha:
            return (
                f"✅ Applied stash {sha[:8]}; {selector} changed while it was "
                "popped, so no stash was dropped (run git_stash_list, then "
                "git_stash_drop on the applied entry if you want it gone)"
            )
        dropped = _run_git(["stash", "drop", selector], cwd=cwd)
        if dropped.returncode != 0:
            return fail(
                f"❌ Stash {sha[:8]} applied but not dropped: "
                f"{dropped.stderr.strip() or dropped.stdout.strip()}"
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
