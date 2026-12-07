"""GitHub App identity credentials (issue #362, PR 3).

Real TOML and a real generated RSA key in ``tmp_path``; a local aiohttp server
stands in for the GitHub API at the HTTP boundary.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from mcp_server_git.identity import app_tokens
from mcp_server_git.identity.app_jwt import build_app_jwt
from mcp_server_git.identity.broker import resolve
from mcp_server_git.identity.refusal import (
    IDENTITY_UNAVAILABLE,
    NO_AGENT_IDENTITY,
    IdentityRefused,
)
from mcp_server_git.utils.redact import redact

APP_ID = 4242
INSTALLATION_ID = 7001
CONFIG = """
[identities.app-bot]
app_id = {app_id}
private_key_file = "{key}"
{extra}
owners = ["acme"]
"""


class FakeGitHub:
    """Counts calls; mints ``ghs_`` tokens expiring after ``ttl``."""

    def __init__(self, public_key) -> None:
        self.public_key = public_key
        self.mints = 0
        self.lookups: list[str] = []
        self.jwt_claims: dict = {}
        self.ttl = timedelta(hours=1)
        self.mint_status = 201
        self.mint_delay = 0.0
        self.installed = True

    async def _claims(self, request: web.Request) -> None:
        bearer = request.headers["Authorization"].removeprefix("Bearer ")
        self.jwt_claims = jwt.decode(bearer, self.public_key, algorithms=["RS256"])

    async def lookup(self, request: web.Request) -> web.Response:
        await self._claims(request)
        self.lookups.append(request.path)
        if not self.installed:
            return web.json_response({}, status=404)
        return web.json_response({"id": INSTALLATION_ID})

    async def mint(self, request: web.Request) -> web.Response:
        await self._claims(request)
        self.mints += 1
        await asyncio.sleep(self.mint_delay)
        if self.mint_status != 201:
            return web.json_response({"message": "Bad credentials"}, status=401)
        expires = (datetime.now(UTC) + self.ttl).isoformat().replace("+00:00", "Z")
        token = f"ghs_{self.mints:02d}" + "x" * 30
        return web.json_response(
            {"token": token, "expires_at": expires}, status=self.mint_status
        )


@pytest.fixture
def rsa_key(tmp_path: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = tmp_path / "app.pem"
    path.write_bytes(pem)
    path.chmod(0o600)
    return path, key.public_key()


@pytest.fixture
async def github(rsa_key, monkeypatch):
    app_tokens.reset_app_caches()
    fake = FakeGitHub(rsa_key[1])
    web_app = web.Application()
    web_app.router.add_get("/repos/{o}/{r}/installation", fake.lookup)
    web_app.router.add_get("/orgs/{o}/installation", fake.lookup)
    web_app.router.add_post("/app/installations/{i}/access_tokens", fake.mint)
    server = TestServer(web_app)
    await server.start_server()
    monkeypatch.setenv("MCP_GIT_GITHUB_API_URL", str(server.make_url("")))
    yield fake
    await server.close()
    app_tokens.reset_app_caches()


def _config(tmp_path: Path, monkeypatch, key: Path, extra: str = "") -> None:
    cfg = tmp_path / "identities.toml"
    cfg.write_text(CONFIG.format(app_id=APP_ID, key=key, extra=extra))
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def test_build_app_jwt_returns_claims_signed_by_app_key_when_verified(rsa_key):
    path, public = rsa_key
    token = build_app_jwt(APP_ID, path.read_text(), now=1_000_000)
    claims = jwt.decode(
        token, public, algorithms=["RS256"], options={"verify_exp": False}
    )
    assert claims == {"iat": 1_000_000 - 60, "exp": 1_000_540, "iss": str(APP_ID)}


async def test_resolve_returns_minted_credential_and_caches_when_installation_set(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    first = await resolve("acme/repo")
    second = await resolve("acme/repo")
    assert first.token.startswith("ghs_01")
    assert first.identity == "app-bot"
    assert first.expires_at is not None
    assert second == first
    assert github.mints == 1
    assert github.lookups == []
    assert github.jwt_claims["iss"] == str(APP_ID)


async def test_resolve_remints_when_token_within_refresh_margin(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    first = await resolve("acme/repo")
    later = datetime.now(UTC) + timedelta(minutes=56)
    monkeypatch.setattr(app_tokens, "_now", lambda: later)
    second = await resolve("acme/repo")
    assert second.token != first.token
    assert github.mints == 2


async def test_resolve_mints_once_when_resolves_are_concurrent(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    github.mint_delay = 0.05
    creds = await asyncio.gather(*(resolve("acme/repo") for _ in range(8)))
    assert github.mints == 1
    assert len({c.token for c in creds}) == 1


async def test_resolve_looks_up_installation_when_installation_id_absent(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0])
    await resolve("acme/repo")
    await resolve("acme/repo")
    assert github.lookups == ["/repos/acme/repo/installation"]
    assert github.mints == 1


async def test_resolve_refuses_no_agent_identity_when_app_not_installed(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0])
    github.installed = False
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == NO_AGENT_IDENTITY
    assert "not installed on acme" in str(exc.value)


async def test_resolve_refuses_unavailable_when_key_is_group_readable(
    tmp_path, monkeypatch, rsa_key, github
):
    rsa_key[0].chmod(0o644)
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert "chmod 600" in str(exc.value)
    assert github.mints == 0


async def test_resolve_refuses_unavailable_when_env_file_and_app_are_mixed(
    tmp_path, monkeypatch, rsa_key, github
):
    env = tmp_path / "x.env"
    env.write_text("GITHUB_TOKEN=ghp_" + "a" * 36 + "\n")
    _config(tmp_path, monkeypatch, rsa_key[0], f'env_file = "{env}"')
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert "not both" in str(exc.value)


async def test_resolve_refuses_unavailable_when_mint_returns_401_without_leaks(
    tmp_path, monkeypatch, rsa_key, github, caplog
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    github.mint_status = 401
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(IdentityRefused) as exc:
            await resolve("acme/repo")
    sent = build_app_jwt(APP_ID, rsa_key[0].read_text())
    seen = str(exc.value) + caplog.text
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert "HTTP 401" in str(exc.value)
    assert sent not in seen
    assert "eyJ" not in seen
    assert "ghs_" not in seen


async def test_resolve_refuses_unavailable_when_api_is_unreachable(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    monkeypatch.setenv("MCP_GIT_GITHUB_API_URL", "http://127.0.0.1:1")
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE


def test_redact_masks_jwt_when_embedded_in_text(rsa_key):
    token = build_app_jwt(APP_ID, rsa_key[0].read_text())
    assert token not in redact(f"Bearer {token} failed")
