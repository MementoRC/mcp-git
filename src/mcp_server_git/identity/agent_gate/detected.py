"""``detected.toml``: repos the active-ruleset auto-detect found gated.

Written ONLY by mcp-git, atomically (temp file in the same directory, then
``os.replace``; file 0600, directory 0700) and ADD-ONLY: entries are never
removed. Readers treat a missing, empty, truncated or otherwise unparseable file
as "no change": the last good set stays in memory, so damage here can never
ungate a repo.
"""

import json
import logging
import os
import re
import tempfile
import threading
import tomllib
from datetime import UTC, datetime
from typing import Any

from .paths import detected_path

logger = logging.getLogger(__name__)

__all__ = ["detected_repos", "record_detected", "reset_detected"]

_SLUG = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_lock = threading.RLock()
_known: dict[str, str] = {}  # slug (lower) -> detected_at (UTC ISO)
_seen: tuple[str, int, int] | None = None


def _parse(text: str) -> dict[str, str]:
    """``{slug: detected_at}``; ``ValueError`` when the shape is wrong."""
    data: dict[str, Any] = tomllib.loads(text)
    repos = data.get("repos")
    if data.get("version") != 1 or not isinstance(repos, dict):
        raise ValueError("not a version 1 detected.toml")
    found: dict[str, str] = {}
    for slug, entry in repos.items():
        stamp = entry.get("detected_at") if isinstance(entry, dict) else None
        if not isinstance(stamp, str) or not _SLUG.match(slug):
            raise ValueError(f"bad entry {slug!r}")
        found[slug.lower()] = stamp
    return found


def _refresh() -> None:
    """Merge the file into memory; any problem leaves the last good set alone."""
    global _seen
    path = detected_path()
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key == _seen:
            return
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    if not text.strip():
        return
    try:
        parsed = _parse(text)
    except ValueError as exc:  # TOMLDecodeError is a ValueError
        logger.warning("Ignoring unreadable %s (%s); keeping last good set", path, exc)
        return
    _seen = key
    for slug, stamp in parsed.items():
        _known.setdefault(slug, stamp)


def _render() -> str:
    lines = [
        "# Written by mcp-git only; add-only. The owner's file is policy.toml.",
        "version = 1",
    ]
    for slug in sorted(_known):
        lines += ["", f"[repos.{json.dumps(slug)}]"]
        lines.append(f"detected_at = {json.dumps(_known[slug])}")
    return "\n".join(lines) + "\n"


def _write() -> None:
    global _seen
    path = detected_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".detected-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_render())
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    stat = path.stat()
    _seen = (str(path), stat.st_mtime_ns, stat.st_size)


def detected_repos() -> frozenset[str]:
    """Lower-cased slugs detected so far (never shrinks within a process)."""
    with _lock:
        _refresh()
        return frozenset(_known)


def record_detected(slug: str) -> None:
    """Add *slug* to ``detected.toml`` (no-op when known; failures only log)."""
    slug = slug.strip().lower()
    if not _SLUG.match(slug):
        return
    with _lock:
        _refresh()
        if slug in _known:
            return
        _known[slug] = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            _write()
        except OSError as exc:
            logger.warning("Could not record %s in detected.toml: %s", slug, exc)


def reset_detected() -> None:
    """Forget the in-memory set (tests only)."""
    global _seen
    with _lock:
        _known.clear()
        _seen = None
