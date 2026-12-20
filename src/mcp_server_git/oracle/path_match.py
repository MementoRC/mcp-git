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

__all__ = ["compile_patterns", "first_protected", "foreign_protected"]


def _fold(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/")).casefold()


def _char_class(pattern: str, start: int) -> tuple[str, int] | None:
    """Regex for the ``[...]`` at *start* and the index after it, or None."""
    close = pattern.find("]", start + 2)  # ``]`` right after ``[`` is a member
    if close < 0:
        return None
    members = pattern[start + 1 : close]
    negate = members[:1] == "!"
    members = re.sub(r"([\\\[\]^&|~])", r"\\\1", members[1:] if negate else members)
    if not members:
        return None
    return f"[{'^' if negate else ''}{members}]", close + 1


def _glob_regex(pattern: str) -> str:
    """Regex for a glob; a ``[...]`` class matches as a class or as literal text."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "[" and (found := _char_class(pattern, i)):
            literal = re.escape(pattern[i : found[1]])
            out.append(f"(?:{found[0]}|{literal})")
            i = found[1]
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
    try:
        return re.compile(body + r"(?:/.*)?", re.DOTALL)
    except re.error:
        raise ProtectedSourceError(f"unsupported protected path {raw!r}") from None


def compile_patterns(patterns: Iterable[str]) -> tuple[re.Pattern[str], ...]:
    """Compile *patterns*; an empty set or a bad entry raises."""
    compiled = tuple(_compile_one(p) for p in patterns)
    if not compiled:
        raise ProtectedSourceError("no protected paths")
    return compiled


def _is_protected(path: str, patterns: Sequence[re.Pattern[str]]) -> bool:
    folded = _fold(path)
    if folded == ".." or folded.startswith("../"):
        return True  # cannot be a repo path; never call it harmless
    return any(p.fullmatch(folded) for p in patterns)


def first_protected(
    files: Iterable[str], patterns: Sequence[re.Pattern[str]]
) -> str | None:
    """The first changed file that a pattern protects, or None."""
    return next((p for p in files if _is_protected(p, patterns)), None)


def foreign_protected(
    files: Iterable[str],
    own: Iterable[str],
    patterns: Sequence[re.Pattern[str]],
) -> str | None:
    """The first protected file of *files* that is not one of the *own* files."""
    known = {_fold(p) for p in own}
    return next(
        (p for p in files if _is_protected(p, patterns) and _fold(p) not in known),
        None,
    )
