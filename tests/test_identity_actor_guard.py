"""Actor guard and App-token invalidation (issue #362, PR 2).

Real TOML and env files in ``tmp_path``; a local aiohttp server plays GitHub.
"""

import asyncio
import logging
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from mcp_server_git.github.client import github_client_context
from mcp_server_git.identity import app_tokens, identity_scope
from mcp_server_git.identity.broker import resolve
from mcp_server_git.identity.credential import fingerprint_of
from mcp_server_git.identity.refusal import (
    IDENTITY_UNAVAILABLE,
    OWNER_CREDENTIAL_REJECTED,
    IdentityRefused,
)
from tests._fake_github_api import OTHER_PAT, VALID_PAT, serve_fake_api

OWNER = "octo-owner"
TARGET = "acme/widget"


def _write_config(tmp_path: Path, monkeypatch, token: str, strict: bool) -> Path:
    env_file = tmp_path / "bot.env"
    env_file.write_text(f"GITHUB_TOKEN={token}\n")
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        f'[policy]\nstrict = {str(strict).lower()}\nowner_logins = ["Octo-Owner"]\n\n'
        f'[identities.bot]\nenv_file = "{env_file}"\ndefault = true\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    return cfg


async def test_resolve_raises_owner_rejected_when_pat_acts_as_owner_in_strict_mode(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = OWNER.upper()
        with pytest.raises(IdentityRefused) as excinfo:
            await resolve(TARGET)
    assert excinfo.value.code == OWNER_CREDENTIAL_REJECTED
    assert excinfo.value.identity == "bot"
    assert VALID_PAT not in str(excinfo.value)


async def test_resolve_warns_and_returns_when_pat_acts_as_owner_in_non_strict_mode(
    tmp_path, monkeypatch, caplog
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=False)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = OWNER
        with caplog.at_level(logging.WARNING):
            cred = await resolve(TARGET)
    assert cred.token == VALID_PAT
    assert OWNER_CREDENTIAL_REJECTED in caplog.text
    assert VALID_PAT not in caplog.text


async def test_resolve_returns_credential_when_pat_acts_as_a_bot_in_strict_mode(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = "agent-bot"
        cred = await resolve(TARGET)
    assert cred.identity == "bot"


async def test_resolve_verifies_once_when_same_fingerprint_is_resolved_twice(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = "agent-bot"
        first = await resolve(TARGET)
        second = await resolve(TARGET)
    assert first.fingerprint == second.fingerprint == fingerprint_of(VALID_PAT)
    assert fake.count("/user") == 1


async def test_resolve_sends_one_user_call_when_first_uses_are_concurrent(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = "agent-bot"
        creds = await asyncio.gather(*(resolve(TARGET) for _ in range(5)))
    assert {c.fingerprint for c in creds} == {fingerprint_of(VALID_PAT)}
    assert fake.count("/user") == 1


def test_evict_token_returns_false_when_no_token_has_fingerprint():
    app_tokens.reset_app_caches()
    assert app_tokens.evict_token("nope") is False


async def test_resolve_reverifies_when_token_is_swapped_under_same_identity(
    tmp_path, monkeypatch
):
    cfg = _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = "agent-bot"
        fake.logins[OTHER_PAT] = OWNER
        await resolve(TARGET)
        env_file = tmp_path / "bot.env"
        env_file.write_text(f"GITHUB_TOKEN={OTHER_PAT}\n")
        for path in (cfg, env_file):  # force an mtime change
            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        with pytest.raises(IdentityRefused) as excinfo:
            await resolve(TARGET)
    assert excinfo.value.code == OWNER_CREDENTIAL_REJECTED
    assert fake.count("/user") == 2


async def test_resolve_raises_identity_unavailable_when_login_unverifiable_in_strict_mode(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch):  # /user answers 401: token unknown
        with pytest.raises(IdentityRefused) as excinfo:
            await resolve(TARGET)
    assert excinfo.value.code == IDENTITY_UNAVAILABLE
    assert excinfo.value.identity == "bot"


async def test_resolve_returns_when_login_unverifiable_in_non_strict_mode(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=False)
    async with serve_fake_api(monkeypatch):
        cred = await resolve(TARGET)
    assert cred.token == VALID_PAT


async def test_resolve_makes_no_user_call_when_no_owner_logins_configured(
    tmp_path, monkeypatch
):
    cfg = _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    cfg.write_text(cfg.read_text().replace('owner_logins = ["Octo-Owner"]', ""))
    async with serve_fake_api(monkeypatch) as fake:
        await resolve(TARGET)
    assert fake.requests == []


@pytest.fixture
def app_config(tmp_path, monkeypatch) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    key_file = tmp_path / "app.pem"
    key_file.write_bytes(pem)
    key_file.chmod(0o600)
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        f'[policy]\nstrict = true\nowner_logins = ["{OWNER}"]\n\n'
        f'[identities.app-bot]\napp_id = 4242\nprivate_key_file = "{key_file}"\n'
        'installation_id = 7001\nowners = ["acme"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    app_tokens.reset_app_caches()
    yield
    app_tokens.reset_app_caches()


async def test_resolve_skips_user_call_when_credential_is_an_app_token(
    app_config, monkeypatch
):
    async with serve_fake_api(monkeypatch) as fake:
        cred = await resolve(TARGET)
    assert cred.expires_at is not None
    assert fake.count("/user") == 0


async def _use_app_client() -> int:
    with identity_scope({"repo_owner": "acme", "repo_name": "widget"}):
        async with github_client_context() as client:
            response = await client.get("/repos/acme/widget")
            return response.status


async def test_client_evicts_app_token_and_remints_when_github_returns_401(
    app_config, monkeypatch
):
    async with serve_fake_api(monkeypatch) as fake:
        fake.reject_repo_calls = True
        assert await _use_app_client() == 401
        assert fake.mints == 1
        fake.reject_repo_calls = False
        assert await _use_app_client() == 200
    assert fake.mints == 2


async def test_client_keeps_app_token_cached_when_github_returns_success(
    app_config, monkeypatch
):
    async with serve_fake_api(monkeypatch) as fake:
        assert await _use_app_client() == 200
        assert await _use_app_client() == 200
    assert fake.mints == 1
