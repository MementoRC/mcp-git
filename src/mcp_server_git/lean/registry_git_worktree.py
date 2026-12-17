"""git_worktree_move tool definition for the git domain (issue #387).

Kept apart from ``registry_git.py`` (size budget). ``wrap_repo_op`` is the
wrapper defined inside ``_register_git_tools``.
"""

from collections.abc import Callable
from typing import Any

from ..git._worktree_ops import git_worktree_move
from ..git.models_worktree import GitWorktreeMove
from .interface import ToolDefinition


def worktree_tool_definitions(
    wrap_repo_op: Callable[..., Any],
) -> list[ToolDefinition]:
    """ToolDefinitions for git_worktree_move."""
    return [
        ToolDefinition(
            name="git_worktree_move",
            implementation=wrap_repo_op(git_worktree_move, mutates_index=True),
            description=(
                "Move a linked worktree to a new path, keeping its checkout, "
                "untracked and ignored files. repo_path must belong to the "
                "same repository as worktree_path. force=true is needed for a "
                "locked worktree"
            ),
            schema=GitWorktreeMove.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
    ]
