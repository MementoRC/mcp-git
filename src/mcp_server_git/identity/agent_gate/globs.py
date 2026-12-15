"""gitignore-style globs for ``[[protected]] paths`` (repo-relative POSIX).

* ``*`` / ``?`` / ``[...]`` never cross a ``/``.
* ``**`` as a whole segment: leading ``**/`` and middle ``/**/`` match zero or
  more directories; trailing ``/**`` matches everything inside.
* Patterns are anchored at the repo root (a leading ``/`` is optional here, but
  policy loading rejects absolute, ``~`` and ``..`` patterns via
  :func:`check_policy_glob`). Use ``**/name`` to match at any depth.
* A pattern that matches a directory covers everything beneath it, so
  ``.github/workflows`` protects ``.github/workflows/ci.yml``.
* ``!`` negation is not supported (there are no exemptions).
"""

import re

__all__ = [
    "check_policy_glob",
    "compile_glob",
    "matches_any",
    "normalize_policy_glob",
    "normalize_repo_path",
]


def _class_regex(segment: str, start: int) -> tuple[str, int] | None:
    """Regex and next index for the ``[...]`` at *start*, None when unclosed."""
    end = segment.find("]", start + 2)
    if end == -1:
        return None
    body = segment[start + 1 : end]
    negate = body[:1] in ("!", "^")
    body = body[1:] if negate else body
    return "[" + ("^" if negate else "") + body.replace("\\", "\\\\") + "]", end + 1


def _segment_regex(segment: str) -> str:
    """One path segment as a regex that cannot cross ``/``."""
    out: list[str] = []
    i = 0
    while i < len(segment):
        char = segment[i]
        klass = _class_regex(segment, i) if char == "[" else None
        if klass:
            out.append(klass[0])
            i = klass[1]
            continue
        out.append({"*": "[^/]*", "?": "[^/]"}.get(char) or re.escape(char))
        i += 1
    return "".join(out)


def check_policy_glob(pattern: str) -> None:
    """``ValueError`` for a policy glob that is absolute, ``~``-based or has ``..``."""
    stripped = pattern.strip()
    if stripped.startswith(("/", "~")):
        raise ValueError(f"absolute or home-relative glob {pattern!r}")
    if ".." in stripped.split("/"):
        raise ValueError(f"'..' segment in glob {pattern!r}")


def normalize_policy_glob(pattern: str) -> str:
    """Validated policy glob with ``.`` and empty segments dropped.

    ``ValueError`` when rejected by :func:`check_policy_glob` (checked before
    normalising, so a leading ``/`` is never normalised away) or when nothing
    is left (``.``, ``./``, ``//``, ``""``). A trailing ``/`` carries no meaning
    (a matched directory already covers its contents) and is dropped.
    """
    check_policy_glob(pattern)
    segments = [s for s in pattern.strip().split("/") if s not in ("", ".")]
    if not segments:
        raise ValueError(f"empty glob {pattern!r}")
    return "/".join(segments)


def compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile *pattern*; ``ValueError`` for an empty or negated pattern."""
    body = pattern.strip().lstrip("/").rstrip("/")
    if not body or body.startswith("!"):
        raise ValueError(f"unsupported glob {pattern!r}")
    segments = body.split("/")
    parts: list[str] = []
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            parts.append(".+" if last else "(?:[^/]+/)*")
        else:
            parts.append(_segment_regex(segment) + ("" if last else "/"))
    try:
        return re.compile("".join(parts))
    except re.error as exc:
        raise ValueError(f"invalid glob {pattern!r}: {exc}") from exc


def normalize_repo_path(path: str) -> str:
    """Repo-relative POSIX form: no ``./``, no leading or trailing ``/``."""
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    return "/".join(parts)


def _prefixes(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def matches_any(patterns: tuple[re.Pattern[str], ...], path: str) -> bool:
    """Whether *path* (or one of its parent directories) matches a pattern."""
    candidates = _prefixes(normalize_repo_path(path))
    return any(p.fullmatch(c) for p in patterns for c in candidates)
