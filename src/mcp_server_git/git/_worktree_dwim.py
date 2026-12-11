"""``git worktree add <path> <name>`` for a branch that exists only on one remote.

Git creates ``<name>`` tracking ``<remote>/<name>`` in that case. The gate
resolves the remote-tracking ref to a SHA (a local ref is fine for that; only
the reviewed-tip exemption must come from GitHub) and the branch is created at
that pinned SHA, then set to track the remote ref.
"""

from ..utils.git_import import Repo

__all__ = ["add_tracking_worktree", "remote_tracking_ref"]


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


def add_tracking_worktree(
    repo: Repo, path: str, name: str, remote_ref: str, sha: str, force: bool
) -> str:
    """Create *name* at *sha* in a new worktree and make it track *remote_ref*."""
    args = ["add", *(["--force"] if force else []), "-b", name, path, sha]
    repo.git.worktree(*args)
    repo.git.branch(f"--set-upstream-to={remote_ref}", name)
    return f"✅ Worktree added at {path} (branch {name}, tracking {remote_ref})"
