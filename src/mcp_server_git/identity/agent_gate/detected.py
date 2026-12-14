"""``detected.toml``: repos the active-ruleset auto-detect found gated.

Written ONLY by mcp-git, atomically (temp file in the same directory, then
``os.replace``; file 0600, directory 0700) and ADD-ONLY: entries are never
removed. A missing, zero-length or blank file is "no change". A file that exists
but cannot be read or parsed (truncated or corrupt TOML, bad schema) also keeps
the last good in-memory set, so damage can never ungate a repo; with no good set
(a fresh process) :func:`detected_repos` raises :class:`DetectedGateError` and
gated operations refuse.
"""

import json
import logging
import os
import re
import tempfile
import threading
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

from ..config import IdentityError
from .paths import detected_path

logger = logging.getLogger(__name__)

__all__ = ["DetectedGateError", "detected_repos", "record_detected", "reset_detected"]

_SLUG = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_TOP_KEYS = frozenset({"version", "repos"})
_ENTRY_KEYS = frozenset({"detected_at"})
_lock = threading.RLock()
_known: dict[str, str] = {}  # slug (lower) -> detected_at (UTC ISO)
_seen: tuple[str, int, int, int] | None = None
_unsaved = False  # a known slug that could not be written yet
_loaded_ok = False  # a good file was loaded (or written) in this process
_load_error: str | None = None  # the file exists but its last load failed


class DetectedGateError(IdentityError):
    """``detected.toml`` exists but cannot be loaded and no good set is in memory.

    The auto-detected gated repos are unknown, so gated operations must refuse
    (fail closed) until the owner repairs or removes the file.
    """

    def __init__(self, path: Path, detail: str) -> None:
        self.path = path
        super().__init__(
            f"detected.toml cannot be loaded ({detail}); repair or delete {path} "
            "(mcp-git recreates it)"
        )


def _seen_reset() -> None:
    global _seen
    _seen = None


def _parse(text: str) -> dict[str, str]:
    """``{slug: detected_at}``; ``ValueError`` when the shape is wrong."""
    data: dict[str, Any] = tomllib.loads(text)
    repos = data.get("repos")
    version = data.get("version")
    # ``True == 1`` and ``1.0 == 1`` in Python; only a real integer 1 is accepted.
    if type(version) is not int or version != 1 or not isinstance(repos, dict):
        raise ValueError("not a version 1 detected.toml")
    if unknown := set(data) - _TOP_KEYS:
        raise ValueError(f"unknown top-level key(s) {sorted(unknown)}")
    found: dict[str, str] = {}
    for slug, entry in repos.items():
        stamp = entry.get("detected_at") if isinstance(entry, dict) else None
        if not isinstance(stamp, str) or not _SLUG.match(slug):
            raise ValueError(f"bad entry {slug!r}")
        if set(entry) - _ENTRY_KEYS:
            raise ValueError(f"unknown key(s) in entry {slug!r}")
        found[slug.lower()] = stamp
    return found


def _bad_file(path: Path, why: object) -> None:
    """Remember that *path* exists but could not be loaded."""
    global _load_error
    _load_error = str(why)
    logger.warning("Ignoring unreadable %s (%s); keeping last good set", path, why)


def _refresh() -> None:
    """Merge the file into memory; any problem leaves the last good set alone.

    A file that is missing, zero-length or blank is fine. One that exists but
    cannot be read or parsed (truncated TOML included) is remembered in
    ``_load_error``; :func:`detected_repos` refuses on it only while no good set
    was ever loaded in this process.
    """
    global _seen, _load_error, _loaded_ok
    path = detected_path()
    try:
        stat = path.stat()
        key = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
        if key == _seen:
            return
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _load_error = None
        return
    except (OSError, UnicodeDecodeError) as exc:
        _bad_file(path, exc)
        return
    if not text.strip():
        _load_error = None
        return
    try:
        parsed = _parse(text)
    except ValueError as exc:  # TOMLDecodeError is a ValueError
        _bad_file(path, exc)
        return
    _seen = key
    _load_error = None
    _loaded_ok = True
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


def _secure_dir(directory: Path) -> None:
    """Create *directory* 0700, or tighten an existing one we own to 0700."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if info.st_mode & 0o077 and info.st_uid == os.geteuid():
        directory.chmod(0o700)


@contextmanager
def _process_lock() -> Iterator[None]:
    """Serialise read-merge-write across processes (best effort off POSIX)."""
    if fcntl is None:
        yield
        return
    directory = detected_path().parent
    _secure_dir(directory)
    fd = os.open(directory / ".detected.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing releases the flock


def _write() -> None:
    global _seen
    path = detected_path()
    _secure_dir(path.parent)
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
    _seen = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _must_refuse() -> bool:
    """The file is damaged and nothing good was ever loaded here (fail closed)."""
    return _load_error is not None and not _loaded_ok


def detected_repos() -> frozenset[str]:
    """Lower-cased slugs detected so far (never shrinks within a process).

    Raises:
        DetectedGateError: ``detected.toml`` exists but cannot be loaded and no
            good set is in memory (e.g. right after a restart). A missing or
            empty file is fine; a damaged one with a good set in memory keeps
            using that set.
    """
    with _lock:
        _refresh()
        if _must_refuse():
            raise DetectedGateError(detected_path(), str(_load_error))
        return frozenset(_known)


def record_detected(slug: str) -> None:
    """Add *slug* to ``detected.toml`` (no-op when known; failures only log)."""
    slug = slug.strip().lower()
    if not _SLUG.match(slug):
        return
    global _unsaved, _loaded_ok
    with _lock:
        _refresh()
        if slug in _known and not _unsaved:
            return
        try:
            with _process_lock():
                _seen_reset()  # another process may have written since _refresh
                _refresh()
                if slug not in _known:
                    _known[slug] = datetime.now(UTC).isoformat(timespec="seconds")
                    _unsaved = True
                if _must_refuse():
                    # Overwriting would drop entries nobody can read; keep the file
                    # for the owner and let detected_repos() refuse.
                    return
                _write()
                _loaded_ok = True
                _unsaved = False
        except OSError as exc:
            # The slug stays gated in memory (never ungate); the next call retries.
            _unsaved = True
            logger.warning("Could not record %s in detected.toml: %s", slug, exc)


def reset_detected() -> None:
    """Forget the in-memory set (tests only)."""
    global _seen, _unsaved, _loaded_ok, _load_error
    with _lock:
        _known.clear()
        _seen = None
        _unsaved = False
        _loaded_ok = False
        _load_error = None
