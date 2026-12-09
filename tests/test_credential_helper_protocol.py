"""Socket credential helper protocol (issue #362, PR 1b part 2).

The helper is exercised as git runs it: a real subprocess talking to a real
Unix socket served by a real ``CredentialServer``, and real ``git credential
fill`` against the configured helper. Only the broker is replaced by a tiny
async resolver (App identities have their own test).
"""

import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from mcp_server_git.git._git_env import git_env
from mcp_server_git.identity.credential import Credential
from mcp_server_git.identity.credential_nonces import NonceRegistry
from mcp_server_git.identity.credential_server import CredentialServer, credential_grant
from mcp_server_git.identity.credential_wire import ENV_NONCE, ENV_SOCKET, HELPER_MODULE

TOKEN = "ghp_" + "t" * 36
TARGET = "acme/widget"
SRC_DIR = Path(__file__).resolve().parents[1] / "src"
BROKEN_HELPER = "!/nonexistent/gh auth git-credential"


async def _resolver(target: str | None) -> Credential:
    return Credential.for_token(TOKEN, "bot")


@pytest.fixture()
def server() -> CredentialServer:
    srv = CredentialServer(resolver=_resolver)
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    gitconfig = home / ".gitconfig"
    gitconfig.write_text(
        f'[credential "https://github.com"]\n\thelper = {BROKEN_HELPER}\n'
    )
    ids = tmp_path / "identities.toml"
    ids.write_text("[policy]\nstrict = false\n")
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(ids))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _run_helper(
    sock: Path,
    nonce: str,
    *,
    host: str = "github.com",
    path: str = f"{TARGET}.git",
    op: str = "get",
) -> subprocess.CompletedProcess:
    # The child does not inherit pytest's ``pythonpath`` ini setting and CI does
    # not install the package, so hand it the absolute src dir (prepended).
    pythonpath = os.pathsep.join(
        p for p in (str(SRC_DIR), os.environ.get("PYTHONPATH", "")) if p
    )
    return subprocess.run(
        [sys.executable, "-m", HELPER_MODULE, op],
        input=f"protocol=https\nhost={host}\npath={path}\n\n",
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": pythonpath,
            ENV_SOCKET: str(sock),
            ENV_NONCE: nonce,
        },
        timeout=30,
        check=False,
    )


def _fill(env: dict[str, str], path: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "credential", "fill"],
        input=f"protocol=https\nhost=github.com\npath={path}\n\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=30,
        check=False,
    )


def test_helper_prints_credentials_when_nonce_live_and_path_bound(server):
    with credential_grant("bot", (TARGET,), server) as grant:
        result = _run_helper(server.socket_path, grant[ENV_NONCE])

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"username=x-access-token\npassword={TOKEN}\n"


@pytest.mark.parametrize("path", [TARGET, f"{TARGET}.git", "ACME/Widget.git"])
def test_helper_accepts_bound_repo_when_path_has_or_lacks_git_suffix(server, path):
    with credential_grant("bot", (TARGET,), server) as grant:
        result = _run_helper(server.socket_path, grant[ENV_NONCE], path=path)

    assert f"password={TOKEN}" in result.stdout


def test_helper_refuses_after_call_ends_when_nonce_revoked(server):
    with credential_grant("bot", (TARGET,), server) as grant:
        live = _run_helper(server.socket_path, grant[ENV_NONCE])
    dead = _run_helper(server.socket_path, grant[ENV_NONCE])

    assert live.returncode == 0
    assert dead.returncode != 0
    assert TOKEN not in dead.stdout + dead.stderr


@pytest.mark.parametrize(
    ("host", "path"),
    [
        ("github.com", "acme/other.git"),
        ("github.com", "evil/widget.git"),
        ("github.com", f"{TARGET}-fork.git"),
        ("gitlab.example.com", f"{TARGET}.git"),
        ("github.com.evil.example", f"{TARGET}.git"),
    ],
)
def test_helper_refuses_when_request_is_not_the_bound_target(server, host, path):
    with credential_grant("bot", (TARGET,), server) as grant:
        result = _run_helper(server.socket_path, grant[ENV_NONCE], host=host, path=path)

    assert result.returncode != 0
    assert result.stdout == ""
    assert TOKEN not in result.stderr
    assert "refused" in result.stderr


def test_helper_refuses_when_nonce_expired():
    now = [0.0]
    registry = NonceRegistry(clock=lambda: now[0], ttl=30.0)
    srv = CredentialServer(resolver=_resolver, registry=registry)
    srv.start()
    try:
        nonce = registry.mint("bot", (TARGET,))
        live = _run_helper(srv.socket_path, nonce)
        now[0] = 31.0
        expired = _run_helper(srv.socket_path, nonce)
    finally:
        srv.stop()

    assert live.returncode == 0
    assert expired.returncode != 0
    assert TOKEN not in expired.stdout


def test_helper_refuses_when_nonce_is_unknown(server):
    result = _run_helper(server.socket_path, "not-a-minted-nonce")

    assert result.returncode != 0
    assert result.stdout == ""


def test_helper_refuses_when_broker_identity_differs_from_grant(server):
    with credential_grant("someone-else", (TARGET,), server) as grant:
        result = _run_helper(server.socket_path, grant[ENV_NONCE])

    assert result.returncode != 0
    assert TOKEN not in result.stdout + result.stderr


@pytest.mark.parametrize("op", ["store", "erase"])
def test_helper_does_nothing_when_operation_is_store_or_erase(server, op):
    with credential_grant("bot", (TARGET,), server) as grant:
        result = _run_helper(server.socket_path, grant[ENV_NONCE], op=op)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_helper_exits_nonzero_when_server_socket_is_gone(server):
    with credential_grant("bot", (TARGET,), server) as grant:
        sock = server.socket_path
        nonce = grant[ENV_NONCE]
    server.stop()

    result = _run_helper(sock, nonce)

    assert result.returncode != 0
    assert "unreachable" in result.stderr


def test_socket_and_directory_are_owner_only_when_server_started(server):
    sock = server.socket_path

    assert stat.S_ISSOCK(os.stat(sock).st_mode)
    assert stat.S_IMODE(os.stat(sock).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(sock.parent).st_mode) == 0o700


def test_socket_lives_under_xdg_runtime_dir_when_set(monkeypatch):
    runtime = Path(tempfile.mkdtemp(prefix="xdg"))  # short: sun_path is ~108 bytes
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    srv = CredentialServer(resolver=_resolver)
    srv.start()
    try:
        assert srv.socket_path.parent.parent == runtime
    finally:
        srv.stop()
        shutil.rmtree(runtime, ignore_errors=True)


def test_two_servers_use_different_socket_paths_when_run_side_by_side():
    first, second = CredentialServer(resolver=_resolver), CredentialServer(_resolver)
    first.start()
    second.start()
    try:
        nonce = first.registry.mint("bot", (TARGET,))
        other = second.registry.mint("bot", (TARGET,))
        paths = (first.socket_path, second.socket_path)
        mine = _run_helper(paths[0], nonce)
        crossed = _run_helper(paths[1], nonce)  # first's nonce is unknown to second
        theirs = _run_helper(paths[1], other)
    finally:
        first.stop()
        second.stop()

    assert paths[0] != paths[1] and paths[0].parent != paths[1].parent
    assert mine.returncode == 0 and theirs.returncode == 0
    assert crossed.returncode != 0


def test_server_closes_connection_when_request_is_not_json(server):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(10)
        conn.connect(str(server.socket_path))
        conn.sendall(b"not json\n")
        reply = conn.recv(4096)

    assert b'"ok": false' in reply
    assert TOKEN.encode() not in reply


def test_git_credential_fill_returns_token_when_grant_replaces_broken_global_helper(
    server, tmp_path
):
    with credential_grant("bot", (TARGET,), server) as grant:
        env = git_env(["git", "fetch"], extra=grant)
        bound = _fill(env, f"{TARGET}.git", tmp_path)
        unbound = _fill(env, "acme/other.git", tmp_path)
    ended = _fill(env, f"{TARGET}.git", tmp_path)

    assert bound.returncode == 0, bound.stderr
    assert f"password={TOKEN}\n" in bound.stdout
    assert "nonexistent" not in bound.stderr
    assert unbound.returncode != 0 and TOKEN not in unbound.stdout
    assert ended.returncode != 0 and TOKEN not in ended.stdout


def test_git_credential_fill_runs_broken_global_helper_when_no_grant(tmp_path):
    result = _fill(git_env(["git", "status"]), f"{TARGET}.git", tmp_path)

    assert "/nonexistent/gh" in result.stderr
