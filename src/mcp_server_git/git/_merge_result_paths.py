"""Paths the actual result of a merge or cherry-pick changes, via ``merge-tree``.

The incoming commits' own diffs miss changes a three-way merge derives: HEAD
renamed ``A`` to a protected ``P`` while the incoming side edits ``A`` makes
the merge land the edit in ``P``. ``git merge-tree --write-tree`` computes the
real result tree (conflicted paths are included in it), which is diffed against
HEAD. Older gits lack the command: the union is then skipped and only the
per-commit paths count.
"""

import logging
import re

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = [
    "changed_paths",
    "merge_result_paths",
    "merge_result_tree",
    "pick_result_paths",
]

# Pinned to what the real merge runs with (run_replaying), so the preview and
# the merge agree whatever the repository's own config says.
DIR_RENAMES = ["-c", "merge.directoryRenames=conflict"]
_MERGE_TREE = (2, 38)  # ``merge-tree --write-tree``
_MERGE_BASE = (2, 40)  # ``merge-tree --merge-base=<commit>``
_VERSION = re.compile(r"(\d+)\.(\d+)")
_TREE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _refuse(detail: str) -> IdentityRefused:
    return IdentityRefused(
        PROTECTED_PATH_REFUSED,
        None,
        None,
        f"merge result paths could not be determined ({detail}); refusing "
        "(fail closed)",
    )


def _git_version(repo: Repo) -> tuple[int, int]:
    try:
        out = str(repo.git.execute(["git", "--version"], env=READ_ONLY_ENV))
    except GitCommandError as exc:  # unknown version: treated as too old
        logger.debug("git --version: %s", clean_git_error_text(exc.stderr, "stderr"))
        return (0, 0)
    found = _VERSION.search(out)
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


def _result_tree(repo: Repo, *args: str) -> str:
    """The tree ``merge-tree`` prints; exit 1 (conflicts) still prints one."""
    try:
        status, out, err = repo.git.execute(
            [
                "git",
                *DIR_RENAMES,
                "merge-tree",
                "--write-tree",
                "--no-messages",
                *args,
            ],
            env=READ_ONLY_ENV,
            with_extended_output=True,
            with_exceptions=False,
        )
    except GitCommandError as exc:
        raise _refuse(clean_git_error_text(exc.stderr, "stderr")) from exc
    lines = str(out).splitlines()
    tree = lines[0].strip() if lines else ""
    if status not in (0, 1) or not _TREE.match(tree):
        raise _refuse(clean_git_error_text(err, "stderr") or f"exit {status}")
    return tree


def _changed(repo: Repo, head: str, tree: str) -> list[str]:
    try:
        out = repo.git.execute(
            [
                "git",
                "diff-tree",
                "-r",
                "--no-renames",
                "--name-only",
                "-z",
                "--end-of-options",
                head,
                tree,
            ],
            env=READ_ONLY_ENV,
        )
    except GitCommandError as exc:
        raise _refuse(clean_git_error_text(exc.stderr, "stderr")) from exc
    return [p for p in str(out).split("\0") if p]


def merge_result_tree(repo: Repo, head: str, source: str) -> str | None:
    """The tree merging *source* into *head* yields (None on a git before 2.38)."""
    if _git_version(repo) < _MERGE_TREE:
        return None
    return _result_tree(repo, head, source)


def changed_paths(repo: Repo, head: str, tree: str) -> list[str]:
    """Paths whose content differs between commit *head* and *tree*."""
    return _changed(repo, head, tree)


def merge_result_paths(repo: Repo, head: str, source: str) -> list[str]:
    """Paths merging *source* into *head* changes (empty on a git before 2.38)."""
    tree = merge_result_tree(repo, head, source)
    return [] if tree is None else _changed(repo, head, tree)


def pick_result_paths(repo: Repo, head: str, shas: list[str]) -> list[str]:
    """Paths cherry-picking each single-parent commit onto *head* changes.

    Needs git 2.40 (``--merge-base``); merge and root commits are skipped (the
    per-commit diff covers them). Each pick is evaluated against *head* alone.
    """
    if _git_version(repo) < _MERGE_BASE:
        return []
    paths: set[str] = set()
    for sha in shas:
        if len(_parents(repo, sha)) != 1:
            continue
        tree = _result_tree(repo, f"--merge-base={sha}^", head, sha)
        paths.update(_changed(repo, head, tree))
    return sorted(paths)


def _parents(repo: Repo, sha: str) -> list[str]:
    try:
        out = repo.git.execute(
            ["git", "rev-list", "--parents", "-n", "1", "--end-of-options", sha],
            env=READ_ONLY_ENV,
        )
    except GitCommandError as exc:
        raise _refuse(clean_git_error_text(exc.stderr, "stderr")) from exc
    return str(out).split()[1:]
