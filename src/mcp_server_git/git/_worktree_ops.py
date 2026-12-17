"""Worktree remove/move operations (split out of operations_extended, #387)."""

from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._operand_guard import option_like
from ._ref_validation import DANGEROUS_CHARS
from .error_text import clean_git_error_text

__all__ = ["git_worktree_remove"]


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
        return fail(f"❌ Failed to remove worktree: {stderr}")
    except Exception as e:
        return fail(f"❌ Error removing worktree: {str(e)}")
