"""Pydantic model for git_worktree_move (issue #387)."""

from pydantic import BaseModel, Field


class GitWorktreeMove(BaseModel):
    repo_path: str = Field(
        description=(
            "Path of a worktree of the same repository as worktree_path "
            "(the main checkout or any linked worktree)"
        )
    )
    worktree_path: str = Field(description="Current path of the worktree to move")
    new_path: str = Field(description="New path for the worktree")
    force: bool = Field(
        default=False,
        description=(
            "Pass --force twice, which git requires to move a locked worktree "
            "(also overrides other move checks)"
        ),
    )
