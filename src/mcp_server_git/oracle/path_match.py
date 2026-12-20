"""Glob matcher for protected paths (#398 phase 2). Pure, no I/O.

Mirrors the guard's own rules (roth_planner ``path_guard``): paths and
patterns are compared case-folded, with ``\\`` read as ``/`` and spelling
variants collapsed by ``posixpath.normpath`` (``a//b``, ``a/./b``). ``**``
crosses ``/``, ``*`` and ``?`` do not, a trailing ``/`` means the directory,
and every entry also protects everything beneath it. All of these only widen
protection; when in doubt a path counts as protected.
"""

import posixpath
import re
from collections.abc import Iterable, Sequence

from .protected import ProtectedSourceError

__all__ = ["compile_patterns", "first_protected"]


def _fold(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/")).casefold()


def _glob_regex(pattern: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            char = pattern[i]
            star = "[^/]*" if char == "*" else "[^/]" if char == "?" else None
            out.append(star or re.escape(char))
            i += 1
    return "".join(out)


def _compile_one(raw: str) -> re.Pattern[str]:
    pattern = raw.strip().replace("\\", "/")
    if not pattern or pattern.startswith("/") or ".." in pattern.split("/"):
        raise ProtectedSourceError(f"unsupported protected path {raw!r}")
    folded = _fold(pattern)
    body = ".*" if folded == "." else _glob_regex(folded)
    return re.compile(body + r"(?:/.*)?", re.DOTALL)


def compile_patterns(patterns: Iterable[str]) -> tuple[re.Pattern[str], ...]:
    """Compile *patterns*; an empty set or a bad entry raises."""
    compiled = tuple(_compile_one(p) for p in patterns)
    if not compiled:
        raise ProtectedSourceError("no protected paths")
    return compiled


def first_protected(
    files: Iterable[str], patterns: Sequence[re.Pattern[str]]
) -> str | None:
    """The first changed file that a pattern protects, or None."""
    for path in files:
        folded = _fold(path)
        if folded == ".." or folded.startswith("../"):
            return path  # cannot be a repo path; never call it harmless
        if any(p.fullmatch(folded) for p in patterns):
            return path
    return None
