"""Worktree remove/move operations (split out of operations_extended, #387)."""

import os

from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._operand_guard import option_like
from ._ref_validation import DANGEROUS_CHARS
from .error_text import clean_git_error_text

__all__ = ["git_worktree_remove", "git_worktree_move"]

_NOT_A_WORKTREE = "is not a working tree"
_WORKTREE_HINT = (
    " (hint: repo_path must be a worktree of the same repository as worktree_path)"
)


def _with_worktree_hint(stderr: str, *paths: str) -> str:
    """Append a hint when git says repo_path is the wrong repository.

    The caller's own paths are blanked first so a path that merely contains the
    phrase cannot trigger the hint on an unrelated failure.
    """
    probe = stderr
    for path in paths:
        probe = probe.replace(path, "")
    return stderr + _WORKTREE_HINT if _NOT_A_WORKTREE in probe else stderr


def _final_move_path(worktree_path: str, new_path: str) -> str:
    """Where git will place the worktree: INSIDE new_path when it is a directory."""
    if os.path.isdir(new_path):
        return os.path.join(new_path, os.path.basename(worktree_path.rstrip("/")))
    return new_path


def git_worktree_remove(
    repo: Repo,
    worktree_path: str,
    force: bool = False,
) -> str:
    """Remove a worktree."""
    if DANGEROUS_CHARS.search(worktree_path) or option_like(worktree_path):
        return fail(f"❌ Invalid characters in worktree path: '{worktree_path}'")

    try:
        args = ["remove"]
        if force:
            args.append("--force")
        args.append(worktree_path)

        repo.git.worktree(*args)
        return f"✅ Removed worktree: {worktree_path}"

    except GitCommandError as e:
        stderr = clean_git_error_text(e.stderr, "stderr")
        stderr = _with_worktree_hint(stderr, worktree_path)
        return fail(f"❌ Failed to remove worktree: {stderr}")
    except Exception as e:
        return fail(f"❌ Error removing worktree: {str(e)}")


def git_worktree_move(
    repo: Repo,
    worktree_path: str,
    new_path: str,
    force: bool = False,
) -> str:
    """Move a linked worktree to a new path (``git worktree move``).

    force=True passes ``--force`` twice, which git requires to move a locked
    worktree.
    """
    for path in (worktree_path, new_path):
        if DANGEROUS_CHARS.search(path) or option_like(path):
            return fail(f"❌ Invalid characters in worktree path: '{path}'")

    try:
        args = ["move"]
        if force:
            args.extend(["--force", "--force"])
        args.extend(["--", worktree_path, new_path])

        final_path = _final_move_path(worktree_path, new_path)
        repo.git.worktree(*args)
        return f"✅ Moved worktree: {worktree_path} → {final_path}"

    except GitCommandError as e:
        stderr = clean_git_error_text(e.stderr, "stderr")
        stderr = _with_worktree_hint(stderr, worktree_path, new_path)
        return fail(f"❌ Failed to move worktree: {stderr}")
    except Exception as e:
        return fail(f"❌ Error moving worktree: {str(e)}")
