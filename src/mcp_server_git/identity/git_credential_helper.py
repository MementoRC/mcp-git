"""Git credential helper: asks the server's Unix socket for a token (#362, PR 1b).

Run by git as ``!<python> -P -m mcp_server_git.identity.git_credential_helper
get``. Only ``get`` does anything (``store``/``erase`` are no-ops). The socket
path and nonce come from the git child env. The token is printed to git on
stdout and never logged; on any refusal the helper prints a redacted message to
stderr and exits non-zero, so git fails closed.
"""

import json
import os
import socket
import sys
from collections.abc import Iterable

from .credential_wire import (
    ENV_NONCE,
    ENV_SOCKET,
    MAX_LINE_BYTES,
    REPLY_TIMEOUT_SECONDS,
)

__all__ = ["main"]

_REQUEST_KEYS = ("protocol", "host", "path")


def _read_attributes(lines: Iterable[str]) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            break
        key, sep, value = line.partition("=")
        if sep:
            attrs[key] = value
    return attrs


def _ask(sock_path: str, request: dict[str, str]) -> dict[str, object]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(REPLY_TIMEOUT_SECONDS)
        conn.connect(sock_path)
        conn.sendall(json.dumps(request).encode("utf-8") + b"\n")
        data = b""
        while not data.endswith(b"\n") and len(data) < MAX_LINE_BYTES:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
    reply = json.loads(data.decode("utf-8"))
    if not isinstance(reply, dict):
        raise ValueError("malformed reply")
    return reply


def _refuse(reason: str) -> int:
    sys.stderr.write(f"mcp-git credential helper: refused ({reason})\n")
    return 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] != "get":
        return 0
    sock_path = os.environ.get(ENV_SOCKET)
    nonce = os.environ.get(ENV_NONCE)
    if not sock_path or not nonce:
        return _refuse("no credential grant for this git call")
    attrs = _read_attributes(sys.stdin)
    request = {"nonce": nonce, **{k: attrs.get(k, "") for k in _REQUEST_KEYS}}
    try:
        reply = _ask(sock_path, request)
    except (OSError, ValueError):
        return _refuse("credential server unreachable")
    password = reply.get("password")
    if reply.get("ok") is not True or not isinstance(password, str) or not password:
        return _refuse("request not authorized")
    sys.stdout.write(f"username=x-access-token\npassword={password}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
