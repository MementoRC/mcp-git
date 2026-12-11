"""Commit exactly the tree the protected-path check saw (#375 item 2).

``git commit`` reads the live index, so a path staged between the check and the
commit (concurrent staging, or a pre-commit hook running ``git add``) would be
committed unchecked. When a protected-path rule applies:

1. ``git write-tree`` pins the index as tree T, and T is what is checked.
2. T is read into a private temp index and ``git commit`` runs with
   ``GIT_INDEX_FILE`` pointing at it, so hooks, signing, ``--amend`` and the
   author/message options behave as before but cannot see later staging.
3. If a hook changed the committed tree (final != T), the changed paths are
   checked as well. A refused path rolls HEAD back to where it was
   (compare-and-swap on the new commit); an allowed change is kept and the live
   index is synced to it when it still equals T.

With no applicable rule nothing is pinned and the commit runs unchanged.
"""

import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure, fail
from ._lock_retry import READ_ONLY_ENV
from ._protected_paths import check_paths
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = ["snapshot_commit", "tree_paths"]

_INDEX_ENV = "GIT_INDEX_FILE"


@dataclass
class _Snapshot:
    tree: str | None = None  # the checked tree; None when no rule applied
    head: str | None = None  # HEAD when the tree was pinned; None if unborn


def _rev(repo: Repo, spec: str) -> str | None:
    try:
        out = repo.git.rev_parse("--verify", "--quiet", spec, env=READ_ONLY_ENV)
    except GitCommandError as exc:
        logger.debug(
            "rev-parse %s: %s", spec, clean_git_error_text(exc.stderr, "stderr")
        )
        return None
    return str(out).strip() or None


def _ls_tree(repo: Repo, rev: str) -> str:
    try:
        return str(repo.git.ls_tree("-r", "--name-only", "-z", rev, env=READ_ONLY_ENV))
    except GitCommandError as exc:  # unborn HEAD: nothing in it
        logger.debug("ls-tree %s: %s", rev, clean_git_error_text(exc.stderr, "stderr"))
        return ""


def _split(out: object) -> list[str]:
    return [p for p in str(out).split("\0") if p]


def tree_paths(repo: Repo, tree: str, amend: bool = False) -> list[str]:
    """Paths the commit of *tree* changes: renames count both sides, deletions too.

    The base is HEAD (``HEAD^`` with *amend*). With no base (unborn branch, root
    amend) every path of *tree* is returned, plus HEAD's paths on a root amend so
    a staged deletion is still seen.
    """
    base = "HEAD^" if amend else "HEAD"
    try:
        out = repo.git.diff_tree(
            "-r", "--no-renames", "--name-only", "-z", base, tree, env=READ_ONLY_ENV
        )
    except GitCommandError as exc:
        logger.debug(
            "tree diff against %s: %s", base, clean_git_error_text(exc.stderr, "stderr")
        )
        out = _ls_tree(repo, tree) + "\0" + (_ls_tree(repo, "HEAD") if amend else "")
    return _split(out)


def _take(repo: Repo, snap: _Snapshot, amend: bool) -> list[str]:
    snap.tree = str(repo.git.write_tree()).strip()
    snap.head = _rev(repo, "HEAD")
    return tree_paths(repo, snap.tree, amend)


def _roll_back(
    repo: Repo, old_head: str | None, new_head: str, refusal: IdentityRefused
) -> ToolFailure:
    try:
        if old_head:
            repo.git.update_ref(
                "-m", "commit: rolled back (protected path)", "HEAD", old_head, new_head
            )
        else:
            repo.git.update_ref("-d", "HEAD", new_head)
        note = "The commit was rolled back."
    except GitCommandError as exc:
        why = clean_git_error_text(exc.stderr, "stderr")
        note = f"ROLLBACK FAILED; HEAD is {new_head}, reset it by hand ({why})."
    hint = f"{refusal.hint} A hook changed the staged tree after the check. {note}"
    return IdentityRefused(
        refusal.code, refusal.target, refusal.identity, hint
    ).as_failure()


def _sync_index(repo: Repo, checked: str, final: str) -> str:
    """Make the live index match a hook-changed commit; a note when it cannot."""
    try:
        if str(repo.git.write_tree()).strip() == checked:
            repo.git.read_tree(final)
            return ""
    except GitCommandError as exc:
        why = clean_git_error_text(exc.stderr, "stderr")
        logger.warning("index sync after hook change failed: %s", why)
    return "\n⚠️  A hook changed the committed tree; the index changed too, so it was not synced"


def _recheck(repo: Repo, snap: _Snapshot, result: str, warnings: list[str]) -> str:
    """Check what a hook added to the checked tree; roll back a refused commit."""
    head, final = _rev(repo, "HEAD"), _rev(repo, "HEAD^{tree}")
    if not head or not final or head == snap.head or final == snap.tree:
        return result
    try:
        delta = _split(
            repo.git.diff_tree(
                "-r", "--no-renames", "--name-only", "-z", snap.tree, final
            )
        )
        warnings.extend(check_paths(repo, lambda: delta))
    except IdentityRefused as refusal:
        return _roll_back(repo, snap.head, head, refusal)
    except GitCommandError as exc:
        unchecked = IdentityRefused(
            PROTECTED_PATH_REFUSED,
            None,
            None,
            "could not check the paths a hook changed "
            f"({clean_git_error_text(exc.stderr, 'stderr')})",
        )
        return _roll_back(repo, snap.head, head, unchecked)
    return result + _sync_index(repo, snap.tree or "", final)


def _pinned(
    repo: Repo,
    snap: _Snapshot,
    commit: Callable[[dict[str, str] | None], str],
    warnings: list[str],
) -> str:
    with tempfile.TemporaryDirectory(prefix="mcp-git-index-") as tmp:
        env = {_INDEX_ENV: os.path.join(tmp, "index")}
        try:
            repo.git.read_tree(snap.tree, env=env)
        except GitCommandError as exc:
            why = clean_git_error_text(exc.stderr, "stderr")
            return fail(f"❌ Commit failed: cannot snapshot the index: {why}")
        result = commit(env)
    if isinstance(result, ToolFailure):
        return result
    return _recheck(repo, snap, result, warnings)


def snapshot_commit(
    repo: Repo, amend: bool, commit: Callable[[dict[str, str] | None], str]
) -> str:
    """Run *commit* on the checked tree; *commit* gets the extra env to apply.

    The env carries ``GIT_INDEX_FILE`` when a rule applied, else ``None``.
    """
    snap = _Snapshot()
    try:
        warnings = check_paths(repo, lambda: _take(repo, snap, amend))
    except IdentityRefused as refusal:
        return refusal.as_failure()
    except GitCommandError as exc:  # e.g. an unmerged index cannot be written
        why = clean_git_error_text(exc.stderr, "stderr")
        return fail(f"❌ Commit failed: cannot snapshot the index: {why}")
    if snap.tree is None:
        result = commit(None)
    else:
        result = _pinned(repo, snap, commit, warnings)
    if warnings and not isinstance(result, ToolFailure):
        return "\n".join([result, *warnings])
    return result
