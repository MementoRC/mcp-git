"""Repository-level lock held across a gated operation's check, act and post-check.

``gated_call`` takes it whenever ``[[protected]]`` rules apply, so a second
mcp-git call cannot move HEAD or a branch between the protected-path check and
the operation (or its post-check). Two layers, one per kind of concurrency:

- in-process: an ``RLock`` per repository common dir, so threads of this
  server serialize and a nested ``gated_call`` on the same thread re-enters;
- cross-process: ``flock`` on ``<git-common-dir>/mcp-git-gate.lock``, shared
  by every worktree of the repository and every mcp-git process. Only the
  outermost holder on a thread takes it (flock locks belong to an open file
  description, so a second fd in this process would deadlock against itself).

The wait is bounded (``WAIT_SECONDS``); a timeout or an unusable lock file
fails closed (``GATE_LOCK_TIMEOUT`` / ``GATE_LOCK_UNAVAILABLE``). The lock file
is never deleted: unlinking a lock file races with a waiter that already
opened it, and an empty file in the git dir costs nothing.

It does not stop a plain ``git`` process run outside mcp-git; those take no
lock. Without ``fcntl`` (Windows) there is no cross-process layer, so taking
the lock refuses (``GATE_LOCK_UNAVAILABLE``, fail closed).
"""

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ..identity.refusal import (
    GATE_LOCK_TIMEOUT,
    GATE_LOCK_UNAVAILABLE,
    IdentityRefused,
)
from ..utils.git_import import GitCommandError, Repo
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "GATE_LOCK_TIMEOUT",
    "GATE_LOCK_UNAVAILABLE",
    "LOCK_NAME",
    "common_dir",
    "repo_gate_lock",
]

LOCK_NAME = "mcp-git-gate.lock"
WAIT_SECONDS = 30.0
_POLL = 0.05


class _Holder:
    """This process's state for one repository's lock."""

    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.depth = 0
        self.fd: int | None = None


_holders: dict[str, _Holder] = {}
_holders_guard = threading.Lock()


def _holder(key: str) -> _Holder:
    with _holders_guard:
        return _holders.setdefault(key, _Holder())


def _unavailable(detail: str) -> IdentityRefused:
    return IdentityRefused(
        GATE_LOCK_UNAVAILABLE,
        None,
        None,
        f"the repository gate lock could not be taken ({detail}); refusing "
        "(fail closed)",
    )


def _timeout(lock: Path, waited: float) -> IdentityRefused:
    return IdentityRefused(
        GATE_LOCK_TIMEOUT,
        None,
        None,
        f"another mcp-git operation held the repository gate lock ({lock}) for "
        f"more than {waited:g}s; refusing (fail closed). Retry when it finishes.",
    )


def common_dir(repo: Repo) -> Path:
    """Absolute ``--git-common-dir`` of *repo* (shared by all its worktrees)."""
    try:
        out = str(
            repo.git.execute(
                ["git", "rev-parse", "--git-common-dir"], env=READ_ONLY_ENV
            )
        ).strip()
    except GitCommandError as exc:
        raise _unavailable(clean_git_error_text(exc.stderr, "stderr")) from exc
    except OSError as exc:  # git missing or not runnable
        raise _unavailable(str(exc)) from exc
    try:
        path = Path(out)
        if not path.is_absolute():
            path = Path(str(repo.working_dir)) / path
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        raise _unavailable(str(exc)) from exc


def _flock(lock: Path, deadline: float, waited: float) -> int:
    """An fd holding an exclusive flock on *lock*; polls until *deadline*."""
    if fcntl is None:
        # No cross-process lock (Windows): refuse rather than gate unserialized.
        raise _unavailable("no cross-process file lock on this platform")
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0), 0o644)
    except OSError as exc:
        raise _unavailable(str(exc)) from exc
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise _timeout(lock, waited) from None
                time.sleep(_POLL)
            except OSError as exc:
                raise _unavailable(str(exc)) from exc
    except BaseException:
        os.close(fd)
        raise


def _release(holder: _Holder) -> None:
    fd, holder.fd = holder.fd, None
    if fd is not None:
        os.close(fd)  # closing the only fd drops the flock


@contextmanager
def repo_gate_lock(repo: Repo, wait: float | None = None) -> Iterator[None]:
    """Hold *repo*'s gate lock (reentrant on one thread) for the ``with`` body.

    Raises:
        IdentityRefused: ``GATE_LOCK_TIMEOUT`` after *wait* seconds (default
            ``WAIT_SECONDS``), ``GATE_LOCK_UNAVAILABLE`` when the lock file
            cannot be opened or the common dir resolved.
    """
    waited = WAIT_SECONDS if wait is None else wait
    deadline = time.monotonic() + waited
    key = common_dir(repo)
    lock = key / LOCK_NAME
    holder = _holder(str(key))
    if not holder.rlock.acquire(timeout=max(waited, 0.0)):
        raise _timeout(lock, waited)
    try:
        if holder.depth == 0:
            holder.fd = _flock(lock, deadline, waited)
        holder.depth += 1
        try:
            yield
        finally:
            holder.depth -= 1
            if holder.depth == 0:
                _release(holder)
    finally:
        holder.rlock.release()
