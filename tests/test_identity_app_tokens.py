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
from mcp_server_git.identity.app_api import Ctx, mint_token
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
        self.install_id = INSTALLATION_ID
        self.mint_bodies: list[dict] = []
        self.mint_body_present: list[bool] = []
        self.rate_limited = False
        self.bad_token: object = None

    async def _claims(self, request: web.Request) -> None:
        bearer = request.headers["Authorization"].removeprefix("Bearer ")
        self.jwt_claims = jwt.decode(bearer, self.public_key, algorithms=["RS256"])

    async def lookup(self, request: web.Request) -> web.Response:
        await self._claims(request)
        self.lookups.append(request.path)
        if not self.installed:
            return web.json_response({}, status=404)
        return web.json_response({"id": self.install_id})

    async def mint(self, request: web.Request) -> web.Response:
        await self._claims(request)
        self.mints += 1
        self.mint_body_present.append(request.can_read_body)
        self.mint_bodies.append(await request.json() if request.can_read_body else {})
        await asyncio.sleep(self.mint_delay)
        if self.rate_limited:
            return web.json_response(
                {}, status=403, headers={"X-RateLimit-Remaining": "0"}
            )
        if int(request.match_info["i"]) != self.install_id:
            return web.json_response({}, status=404)
        if self.mint_status != 201:
            return web.json_response({"message": "Bad credentials"}, status=401)
        expires = (datetime.now(UTC) + self.ttl).isoformat().replace("+00:00", "Z")
        token = f"ghs_{self.mints:02d}" + "x" * 30
        if self.bad_token is not None:
            token = self.bad_token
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
    assert first.token == "ghs_01" + "x" * 30
    assert first.identity == "app-bot"
    assert first.expires_at is not None
    assert second == first
    assert github.mints == 1
    assert github.lookups == []
    assert github.jwt_claims["iss"] == str(APP_ID)


async def test_mint_token_posts_repositories_and_permissions_when_both_given(
    rsa_key, github
):
    ctx = Ctx("acme/repo", "app-bot")
    perms = {"checks": "write", "contents": "read"}
    app_jwt = build_app_jwt(APP_ID, rsa_key[0].read_text())
    await mint_token(app_jwt, INSTALLATION_ID, "acme", ctx, "repo", perms)
    assert github.mint_bodies == [{"repositories": ["repo"], "permissions": perms}]


async def test_mint_token_posts_no_body_when_repo_and_permissions_absent(
    rsa_key, github
):
    app_jwt = build_app_jwt(APP_ID, rsa_key[0].read_text())
    await mint_token(app_jwt, INSTALLATION_ID, "acme", Ctx("acme", "app-bot"))
    assert github.mint_body_present == [False]


async def test_mint_token_raises_when_permissions_map_is_empty(rsa_key, github):
    app_jwt = build_app_jwt(APP_ID, rsa_key[0].read_text())
    with pytest.raises(ValueError, match="empty"):
        await mint_token(
            app_jwt, INSTALLATION_ID, "acme", Ctx("acme", "app-bot"), "repo", {}
        )
    assert github.mints == 0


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


@pytest.mark.parametrize("mode", [0o640, 0o644])
async def test_resolve_refuses_unavailable_when_key_is_group_or_world_readable(
    tmp_path, monkeypatch, rsa_key, github, mode
):
    """Owner decision 2026-12-09: a group/world-accessible key is refused."""
    rsa_key[0].chmod(mode)
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert f"chmod 600 {rsa_key[0]}" in str(exc.value)
    assert github.mints == 0
    assert github.lookups == []


@pytest.mark.parametrize("mode", [0o600, 0o400])
async def test_resolve_mints_when_key_is_owner_only(
    tmp_path, monkeypatch, rsa_key, github, mode
):
    rsa_key[0].chmod(mode)
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    cred = await resolve("acme/repo")
    assert cred.token
    assert github.mints == 1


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


async def test_resolve_restricts_token_to_repo_when_target_names_one(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    await resolve("acme/repo")
    await resolve("acme/other")
    assert github.mint_bodies == [
        {"repositories": ["repo"]},
        {"repositories": ["other"]},
    ]


async def test_resolve_refuses_unavailable_when_repo_is_dot_segment_traversal(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0])
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/../../repos/victim/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert github.lookups == []


async def test_resolve_refuses_unavailable_when_mint_is_rate_limited(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    github.rate_limited = True
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert "HTTP 429" in str(exc.value)


async def test_resolve_refuses_unavailable_when_token_is_not_a_string(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0], f"installation_id = {INSTALLATION_ID}")
    github.bad_token = 12345
    with pytest.raises(IdentityRefused) as exc:
        await resolve("acme/repo")
    assert exc.value.code == IDENTITY_UNAVAILABLE


async def test_resolve_looks_up_again_when_cached_installation_is_stale(
    tmp_path, monkeypatch, rsa_key, github
):
    _config(tmp_path, monkeypatch, rsa_key[0])
    await resolve("acme/repo")
    github.install_id = INSTALLATION_ID + 1
    monkeypatch.setattr(
        app_tokens, "_now", lambda: datetime.now(UTC) + timedelta(minutes=56)
    )
    cred = await resolve("acme/repo")
    assert len(github.lookups) == 2
    assert cred.token.startswith("ghs_")


def test_identity_for_slug_carries_commit_attribution_when_app_configures_it(
    tmp_path, monkeypatch, rsa_key
):
    from mcp_server_git.identity.config import identity_for_slug

    extra = 'gpg_key = "ABCD"\nauthor_name = "Bot"\nauthor_email = "bot@x.io"\nrepos = ["acme/repo"]'
    _config(tmp_path, monkeypatch, rsa_key[0], extra)
    identity = identity_for_slug("acme/repo")
    assert identity is not None
    assert (identity.gpg_key, identity.author_name, identity.author_email) == (
        "ABCD",
        "Bot",
        "bot@x.io",
    )


def test_resolve_push_auth_returns_identity_auth_when_identity_is_an_app(
    tmp_path, monkeypatch, rsa_key
):
    from mcp_server_git.git._push_auth import resolve_push_auth

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)
    _config(tmp_path, monkeypatch, rsa_key[0], 'repos = ["acme/repo"]')
    auth = resolve_push_auth(None, "https://github.com/acme/repo.git")  # type: ignore[arg-type]
    assert auth is not None
    assert (auth.source, auth.targets) == ("identity:app-bot", ("acme/repo",))


def test_redact_masks_jwt_when_embedded_in_text(rsa_key):
    token = build_app_jwt(APP_ID, rsa_key[0].read_text())
    assert token not in redact(f"Bearer {token} failed")
