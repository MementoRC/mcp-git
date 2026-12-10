"""Which paths an add / restore / apply would touch, for early protected-path checks.

Every function swallows git errors and returns what it could find: the real
operation reports its own failure, and the commit-time check is the backstop.
"""

import logging
import re
from pathlib import Path

from ..utils.git_import import GitCommandError, Repo
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = ["add_paths", "apply_paths", "pathspec_paths"]

_DRY_RUN_LINE = re.compile(r"^(?:add|remove) '(.*)'$")
# Old names the numstat (which lists one name per file) leaves out.
_PATCH_SOURCE = re.compile(
    r"^(?:rename from |copy from |--- a/)(.+?)(?:\t.*)?$", re.MULTILINE
)


def add_paths(
    repo: Repo,
    files: list[str] | None,
    update_only: bool,
    patterns: list[str] | None,
    force: bool,
) -> list[str]:
    """Paths ``git add`` would stage, from its ``--dry-run`` report."""
    args = ["--dry-run"]
    if force:
        args.append("-f")
    if update_only:
        args.append("-u")
    else:
        args.extend(["--", *(files or patterns or [])])
    try:
        out = repo.git.add(*args)
    except GitCommandError as exc:
        logger.debug("add dry-run: %s", clean_git_error_text(exc.stderr, "stderr"))
        return list(files or [])
    found = [
        m.group(1) for line in out.splitlines() if (m := _DRY_RUN_LINE.match(line))
    ]
    return found + list(files or [])


def pathspec_paths(
    repo: Repo, pathspecs: list[str], source: str | None = None
) -> list[str]:
    """The pathspecs themselves plus the tracked files they expand to.

    With *source* the expansion also covers that tree (``--with-tree``), so a
    file present only in the restore source is found.
    """
    try:
        extra = [f"--with-tree={source}"] if source else []
        out = repo.git.ls_files("-z", *extra, "--", *pathspecs)
    except GitCommandError as exc:
        logger.debug("ls-files: %s", clean_git_error_text(exc.stderr, "stderr"))
        return list(pathspecs)
    return [*pathspecs, *(p for p in str(out).split("\0") if p)]


def _numstat_paths(out: str) -> list[str]:
    """Paths of ``git apply --numstat -z`` output (``added<TAB>deleted<TAB>path``)."""
    return [r.split("\t", 2)[2] for r in out.split("\0") if r.count("\t") >= 2]


def apply_paths(repo: Repo, patch: str, reverse: bool) -> list[str]:
    """Paths named by the patch file, rename and copy sources included."""
    args = ["--numstat", "-z", *(["--reverse"] if reverse else []), patch]
    try:
        paths = _numstat_paths(str(repo.git.apply(*args)))
        text = Path(patch).read_text(encoding="utf-8", errors="replace")
    except GitCommandError as exc:
        logger.debug("apply numstat: %s", clean_git_error_text(exc.stderr, "stderr"))
        return []
    return [*paths, *_PATCH_SOURCE.findall(text)]
