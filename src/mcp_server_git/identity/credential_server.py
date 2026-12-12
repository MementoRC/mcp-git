"""Unix-socket credential server for the git credential helper (#362, PR 1b).

Git operations run synchronously on the server's event loop, so the socket is
served from its own thread and loop; the helper (a child of git) would
otherwise deadlock against the blocked loop. The socket lives in a fresh
``0700`` directory (``$XDG_RUNTIME_DIR`` when set, else the temp dir) and is
``0600``; the directory name is unique per server instance, so the :4100 and
:4120 servers never collide. A request is answered only for a live nonce whose
bound target matches the requested host/path; the token comes from the broker.
"""

import asyncio
import atexit
import json
import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import broker
from .app_tokens import evict_token
from .credential import Credential
from .credential_nonces import NonceRegistry, match_target
from .credential_wire import ENV_NONCE, ENV_SOCKET, MAX_LINE_BYTES
from .refusal import IdentityRefused

logger = logging.getLogger(__name__)
# The servers default to WARNING (no -v), which would hide the one INFO line per
# served grant that shows the helper was used. Records still propagate to the
# root stderr handler (and so the journal); the root level is left alone.
logger.setLevel(logging.INFO)

__all__ = ["CredentialServer", "credential_grant", "shared_server"]

Resolver = Callable[[str | None], Awaitable[Credential]]
_MAX_SOCKET_PATH = 100  # sun_path is 108 bytes on Linux
_START_TIMEOUT_SECONDS = 10.0
_READ_TIMEOUT_SECONDS = 10.0


def _runtime_base() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and os.path.isdir(runtime):
        return runtime
    return tempfile.gettempdir()


def _text(request: dict[str, Any], key: str) -> str:
    value = request.get(key)
    return value if isinstance(value, str) else ""


def _deny(reason: str) -> dict[str, object]:
    logger.warning("git helper request refused: %s", reason)
    return {"ok": False, "error": "refused"}


class CredentialServer:
    """One per server process; ``socket_path`` is unique per instance."""

    def __init__(
        self, resolver: Resolver | None = None, registry: NonceRegistry | None = None
    ) -> None:
        self.registry = registry or NonceRegistry()
        self._resolver = resolver
        self._dir: Path | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._socket_path: Path | None = None

    @property
    def socket_path(self) -> Path:
        if self._socket_path is None:
            raise RuntimeError("credential server not started")
        return self._socket_path

    async def _resolve(self, target: str) -> Credential:
        resolver = self._resolver or broker.resolve
        return await resolver(target)

    async def answer(
        self, request: object, served: list[str] | None = None
    ) -> dict[str, object]:
        """Reply for one helper request (no I/O: unit-testable directly).

        An ``erase`` action (git got a 401 for what it was served) evicts the
        App tokens served to that nonce. Otherwise this is a credential ``get``:
        on a grant, the INFO line is appended to *served* (never logged here):
        the caller logs it once the reply has actually been delivered.
        """
        if isinstance(request, dict) and request.get("action") == "erase":
            return self._erase(_text(request, "nonce"))
        return await self._get(request, served)

    def _erase(self, nonce: str) -> dict[str, object]:
        """Evict what *nonce* was served; unknown or expired nonces are a no-op."""
        if self.registry.lookup(nonce) is None:
            return {"ok": True}
        evicted = sum(evict_token(fp) for fp in self.registry.take_served(nonce))
        if evicted:
            logger.info("credential rejected by git: evicted %d App token(s)", evicted)
        return {"ok": True}

    async def _get(
        self, request: object, served: list[str] | None
    ) -> dict[str, object]:
        if not isinstance(request, dict):
            return _deny("malformed request")
        grant = self.registry.lookup(_text(request, "nonce"))
        if grant is None:
            return _deny("nonce not live")
        target = match_target(
            grant,
            _text(request, "protocol"),
            _text(request, "host"),
            _text(request, "path"),
        )
        if target is None:
            return _deny("host/path is not the bound target")
        try:
            credential = await self._resolve(target)
        except IdentityRefused as refusal:
            return _deny(f"broker refused ({refusal.code})")
        except Exception as exc:  # fail closed on any resolver failure
            return _deny(f"broker error ({type(exc).__name__})")
        if self.registry.lookup(_text(request, "nonce")) is not grant:
            return _deny("grant revoked while the broker was resolving")
        if credential.identity != grant.identity:
            return _deny("identity changed since the call started")
        self.registry.note_served(_text(request, "nonce"), credential.fingerprint)
        if served is not None:
            served.append(
                f"credential grant served identity={credential.identity} "
                f"target={target} host={_text(request, 'host')}"
            )
        return {"ok": True, "password": credential.token}

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), _READ_TIMEOUT_SECONDS)
            try:
                request = json.loads(line)
            except ValueError:
                request = None
            served: list[str] = []
            reply = await self.answer(request, served)
            writer.write(json.dumps(reply).encode("utf-8") + b"\n")
            await writer.drain()
            for line in served:  # delivered: only now is the grant "served"
                logger.info("%s", line)
        except (OSError, TimeoutError, ValueError):
            pass
        finally:
            writer.close()

    def _serve(self, loop: asyncio.AbstractEventLoop, path: Path) -> None:
        asyncio.set_event_loop(loop)
        try:
            server = loop.run_until_complete(
                asyncio.start_unix_server(self._handle, str(path), limit=MAX_LINE_BYTES)
            )
            os.chmod(path, 0o600)
        except BaseException as exc:  # reported to start()
            self._error = exc
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        loop.run_forever()
        server.close()
        loop.run_until_complete(server.wait_closed())
        loop.close()

    def start(self) -> None:
        # mkdtemp creates the directory owner-only (0700) atomically.
        directory = Path(
            tempfile.mkdtemp(prefix=f"mcpcred-{os.getpid()}-", dir=_runtime_base())
        )
        path = directory / "cred.sock"
        if len(str(path)) > _MAX_SOCKET_PATH:
            shutil.rmtree(directory, ignore_errors=True)
            raise OSError(f"credential socket path too long: {path}")
        self._dir, self._socket_path = directory, path
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._serve,
            args=(self._loop, path),
            name="mcp-git-credential-server",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(_START_TIMEOUT_SECONDS) or self._error is not None:
            self.stop()
            raise OSError(f"credential server failed to start: {self._error!r}")

    def stop(self) -> None:
        loop, thread = self._loop, self._thread
        if loop is not None and thread is not None and thread.is_alive():
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
        self._loop = self._thread = self._dir = None


_shared: CredentialServer | None = None
_shared_lock = threading.Lock()


def shared_server() -> CredentialServer:
    """The process-wide server, started on first use and stopped at exit."""
    global _shared
    with _shared_lock:
        if _shared is None:
            server = CredentialServer()
            server.start()
            atexit.register(server.stop)
            _shared = server
        return _shared


@contextmanager
def credential_grant(
    identity: str, targets: tuple[str, ...], server: CredentialServer | None = None
) -> Iterator[dict[str, str]]:
    """Mint a nonce for one git call; yield the child env; revoke on exit."""
    server = server or shared_server()
    nonce = server.registry.mint(identity, targets)
    try:
        yield {ENV_SOCKET: str(server.socket_path), ENV_NONCE: nonce}
    finally:
        server.registry.revoke(nonce)
