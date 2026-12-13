"""A git 401 (credential ``erase``) evicts the served App token (#372 item 4).

The server is real, the broker is real and talks to the fake GitHub API of the
App-token tests; only PAT cases use an injected resolver.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from mcp_server_git.identity import app_tokens
from mcp_server_git.identity.credential import Credential
from mcp_server_git.identity.credential_nonces import NonceRegistry
from mcp_server_git.identity.credential_server import CredentialServer, credential_grant
from mcp_server_git.identity.credential_wire import ENV_NONCE
from tests.test_credential_helper_protocol import _run_helper
from tests.test_identity_app_tokens import (
    INSTALLATION_ID,
    FakeGitHub,
    _config,
    github,  # noqa: F401
    rsa_key,  # noqa: F401
)

TARGET = "acme/widget"
PAT = "ghp_" + "p" * 36


def _get(nonce: str) -> dict[str, str]:
    return {
        "nonce": nonce,
        "protocol": "https",
        "host": "github.com",
        "path": f"{TARGET}.git",
    }


def _erase(nonce: str) -> dict[str, str]:
    return {"action": "erase", "nonce": nonce}


@pytest.fixture
def app(
    tmp_path,
    monkeypatch,
    rsa_key,  # noqa: F811
    github,  # noqa: F811
) -> tuple[CredentialServer, FakeGitHub]:
    """A real server over the real broker and the fake GitHub API."""
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    return CredentialServer(registry=NonceRegistry()), github


async def test_answer_mints_new_app_token_when_erase_follows_get(app):
    server, fake = app
    nonce = server.registry.mint("app-bot", (TARGET,))

    first = await server.answer(_get(nonce))
    erased = await server.answer(_erase(nonce))
    second = await server.answer(_get(nonce))

    assert erased == {"ok": True}
    assert fake.mints == 2
    assert first["password"] != second["password"]


async def test_answer_reuses_app_token_when_no_erase_arrives(app):
    server, fake = app
    nonce = server.registry.mint("app-bot", (TARGET,))

    first = await server.answer(_get(nonce))
    second = await server.answer(_get(nonce))

    assert fake.mints == 1
    assert first == second


async def test_answer_keeps_app_token_when_erase_names_unknown_nonce(app):
    server, fake = app
    nonce = server.registry.mint("app-bot", (TARGET,))
    await server.answer(_get(nonce))

    erased = await server.answer(_erase("not-a-live-nonce"))
    await server.answer(_get(nonce))

    assert erased == {"ok": True}
    assert fake.mints == 1


async def test_answer_keeps_app_token_when_erase_names_another_nonce(app):
    server, fake = app
    served = server.registry.mint("app-bot", (TARGET,))
    idle = server.registry.mint("app-bot", (TARGET,))
    await server.answer(_get(served))

    await server.answer(_erase(idle))
    await server.answer(_get(served))

    assert fake.mints == 1


async def test_answer_leaves_app_cache_alone_when_erase_follows_pat_get(monkeypatch):
    async def resolver(target: str | None) -> Credential:
        return Credential.for_token(PAT, "bot")

    app_cred = Credential.for_token(
        "ghs_" + "a" * 36, "app-bot", datetime.now(UTC) + timedelta(hours=1)
    )
    key = ("app-bot", 1, 2, "widget")
    monkeypatch.setattr(app_tokens, "_tokens", {key: app_cred})
    server = CredentialServer(resolver=resolver, registry=NonceRegistry())
    nonce = server.registry.mint("bot", (TARGET,))

    got = await server.answer(_get(nonce))
    erased = await server.answer(_erase(nonce))

    assert got == {"ok": True, "password": PAT}
    assert erased == {"ok": True}
    assert app_tokens._tokens == {key: app_cred}


async def test_answer_never_returns_token_when_erase_succeeds(app):
    server, _ = app
    nonce = server.registry.mint("app-bot", (TARGET,))
    first = await server.answer(_get(nonce))

    erased = await server.answer(_erase(nonce))

    assert str(first["password"]) not in repr(erased)


async def test_helper_erase_evicts_app_token_when_run_by_git(app):
    server, fake = app
    server.start()
    try:
        with credential_grant("app-bot", (TARGET,), server) as grant:
            args = (server.socket_path, grant[ENV_NONCE])
            first = await asyncio.to_thread(_run_helper, *args)
            erase = await asyncio.to_thread(_run_helper, *args, op="erase")
            second = await asyncio.to_thread(_run_helper, *args)
    finally:
        server.stop()

    assert (erase.returncode, erase.stdout, erase.stderr) == (0, "", "")
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout != second.stdout
    assert fake.mints == 2


async def test_helper_erase_exits_zero_when_server_is_unreachable(tmp_path):
    result = await asyncio.to_thread(
        _run_helper, tmp_path / "gone.sock", "n", op="erase"
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
