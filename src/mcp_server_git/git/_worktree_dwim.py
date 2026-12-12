"""``git worktree add <path> <name>`` for a branch that exists only on one remote.

Git creates ``<name>`` tracking ``<remote>/<name>`` in that case. The gate
resolves the remote-tracking ref to a SHA (a local ref is fine for that; only
the reviewed-tip exemption must come from GitHub) and the branch is created at
that pinned SHA, then set to track the remote ref.
"""

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure, fail
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

__all__ = ["add_tracking_worktree", "remote_tracking_ref", "verify_worktree_head"]


def remote_tracking_ref(repo: Repo, name: str) -> str | None:
    """``<remote>/<name>`` when *name* is no local branch and exactly one remote has it."""
    if name in [head.name for head in repo.heads]:
        return None
    found: list[str] = []
    for remote in repo.remotes:
        try:
            refs = [ref.name for ref in remote.refs]
        except AssertionError:  # a remote without any fetched ref
            continue
        found.extend(r for r in refs if r == f"{remote.name}/{name}")
    return found[0] if len(found) == 1 else None


def _undo(repo: Repo, path: str, name: str | None) -> str:
    """Remove the worktree just created (and its new branch); report what is left."""
    left: list[str] = []
    try:
        repo.git.worktree("remove", "--force", path)
    except GitCommandError as exc:
        left.append(f"worktree {path} ({clean_git_error_text(exc.stderr, 'stderr')})")
    if name:
        try:
            repo.git.branch("-D", name)
        except GitCommandError as exc:
            left.append(f"branch {name} ({clean_git_error_text(exc.stderr, 'stderr')})")
    return (
        "rolled back"
        if not left
        else f"NOT fully rolled back; remove {', '.join(left)}"
    )


def add_tracking_worktree(
    repo: Repo, path: str, name: str, remote_ref: str, sha: str, force: bool
) -> str:
    """Create *name* at *sha* in a new worktree and make it track *remote_ref*.

    Transactional: when the upstream cannot be set the new worktree and branch
    are removed again, so a retry does not meet half-created state.
    """
    args = ["add", *(["--force"] if force else []), "-b", name, path, sha]
    repo.git.worktree(*args)
    try:
        repo.git.branch(f"--set-upstream-to={remote_ref}", name)
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        note = _undo(repo, path, name)
        return fail(f"❌ Could not set upstream {remote_ref} ({detail}); {note}")
    return f"✅ Worktree added at {path} (branch {name}, tracking {remote_ref})"


def verify_worktree_head(repo: Repo, path: str, sha: str) -> ToolFailure | None:
    """None when the new worktree at *path* is on the checked *sha*; else undo and refuse.

    ``git worktree add <path> <branch>`` re-resolves the branch name, so a branch
    that moved after the protected-path check would land unchecked commits.
    """
    try:
        landed = str(
            repo.git.execute(
                ["git", "-C", path, "rev-parse", "--verify", "HEAD"],
                env=READ_ONLY_ENV,
            )
        ).strip()
    except GitCommandError as exc:
        landed = ""
        reason = clean_git_error_text(exc.stderr, "stderr")
    else:
        reason = ""
    if landed == sha:
        return None
    note = _undo(repo, path, None)
    where = f"HEAD landed on {landed[:12]}" if landed else f"HEAD unreadable: {reason}"
    hint = (
        f"the branch moved between the protected-path check ({sha[:12]}) and the "
        f"worktree creation ({where}); {note}. Retry."
    )
    return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, hint).as_failure()
