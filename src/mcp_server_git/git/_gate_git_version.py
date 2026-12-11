"""The git version the protected-path gate needs, probed once per process.

The merge gate previews the result with ``git merge-tree --write-tree``
(git 2.38); the cherry-pick gate previews each pick with
``merge-tree --write-tree --merge-base=<commit>`` (git 2.40). Without them
derived changes (a rename carrying an edit into a protected path) go unseen,
so when rules apply an older git is refused rather than checked partially
(owner decision, #378). Rebase and continue share the merge floor (2.38).
"""

import logging
import re

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = [
    "MIN_GATE_GIT",
    "MIN_PICK_GIT",
    "git_version",
    "require_gate_git",
    "reset_version_cache",
]

MIN_GATE_GIT = (2, 38)  # merge-tree --write-tree: merge, rebase, continue
MIN_PICK_GIT = (2, 40)  # merge-tree --merge-base=<commit>: cherry-pick
_VERSION = re.compile(r"(\d+)\.(\d+)")
_cached: tuple[int, int] | None = None


def _probe(repo: Repo) -> tuple[int, int]:
    """``(major, minor)`` of the git GitPython runs; ``(0, 0)`` when unknown."""
    try:
        out = str(repo.git.execute(["git", "--version"], env=READ_ONLY_ENV))
    except GitCommandError as exc:
        logger.debug("git --version: %s", clean_git_error_text(exc.stderr, "stderr"))
        return (0, 0)
    found = _VERSION.search(out)
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


def git_version(repo: Repo) -> tuple[int, int]:
    """The cached git version (a failed probe is not cached: it is retried)."""
    global _cached
    if _cached is None:
        found = _probe(repo)
        if found == (0, 0):
            return found
        _cached = found
    return _cached


def reset_version_cache() -> None:
    """Forget the probed version (tests only)."""
    global _cached
    _cached = None


def require_gate_git(
    repo: Repo, minimum: tuple[int, int] = MIN_GATE_GIT, operation: str = "merge"
) -> None:
    """Refuse unless git is at least *minimum* (default ``MIN_GATE_GIT``).

    Raises:
        IdentityRefused: ``PROTECTED_PATH_REFUSED`` naming the minimum version.
    """
    have = git_version(repo)
    if have >= minimum:
        return
    need = ".".join(map(str, minimum))
    shown = "unknown" if have == (0, 0) else ".".join(map(str, have))
    raise IdentityRefused(
        PROTECTED_PATH_REFUSED,
        None,
        None,
        f"git {shown} is too old for the protected-path check of {operation} "
        f"(its `git merge-tree` preview needs git {need}): upgrade git to {need} "
        "or newer; refusing (fail closed)",
    )
