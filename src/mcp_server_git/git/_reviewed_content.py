"""Content-level check of reviewed exemptions.

A path whose incoming commits are all reviewed is exempt from the protected-path
check, but a merge can still derive NEW content there (a reviewed rename into a
protected path carrying an unreviewed edit of the old name). So a path of the
merge-result tree stays exempt only when its entry equals the entry at that
path in some reviewed tip's tree (absent in both counts as equal).
"""

from collections.abc import Iterable

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

__all__ = ["unreviewed_content_paths"]

_CHUNK = 200


def _refuse(detail: str) -> IdentityRefused:
    return IdentityRefused(
        PROTECTED_PATH_REFUSED,
        None,
        None,
        f"reviewed content could not be compared ({detail}); refusing (fail closed)",
    )


def _entries(repo: Repo, rev: str, paths: list[str]) -> dict[str, str]:
    """``{path: "<mode> <type> <sha>"}`` of *paths* in *rev* (absent: no key).

    One ``ls-tree`` per chunk; ``-t`` also lists a directory at the path, so a
    file replaced by a directory differs from an absent path.
    """
    found: dict[str, str] = {}
    for start in range(0, len(paths), _CHUNK):
        try:
            out = repo.git.execute(
                [
                    "git",
                    "--literal-pathspecs",
                    "ls-tree",
                    "-r",
                    "-t",
                    "-z",
                    rev,
                    "--",
                    *paths[start : start + _CHUNK],
                ],
                env=READ_ONLY_ENV,
            )
        except GitCommandError as exc:
            raise _refuse(clean_git_error_text(exc.stderr, "stderr")) from exc
        for record in str(out).split("\0"):
            meta, _, path = record.partition("\t")
            if path:
                found[path] = meta
    return found


def unreviewed_content_paths(
    repo: Repo, tree: str, tips: Iterable[str], paths: Iterable[str]
) -> set[str]:
    """Of *paths*, those whose entry in *tree* matches no reviewed tip's entry."""
    remaining = sorted(set(paths))
    if not remaining:
        return set()
    wanted = _entries(repo, tree, remaining)
    for tip in tips:
        if not remaining:
            break
        have = _entries(repo, tip, remaining)
        remaining = [p for p in remaining if have.get(p) != wanted.get(p)]
    return set(remaining)
