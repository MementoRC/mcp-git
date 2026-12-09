"""Tests for the PR #371 review fixes: SSH gate, ungranted push, mint errors,
reload hooks and the per-loop actor-guard lock. Real TOML, real fake API."""

import asyncio
import os
from pathlib import Path

import pytest

from mcp_server_git.git._push_auth import refuse_ungranted_push
from mcp_server_git.git._transport_auth import url_transport_auth
from mcp_server_git.identity import actor_guard, app_tokens
from mcp_server_git.identity.broker import identity_for_target, resolve
from mcp_server_git.identity.config import on_map_reload
from mcp_server_git.identity.refusal import (
    IDENTITY_UNAVAILABLE,
    NO_AGENT_IDENTITY,
    IdentityRefused,
)
from tests._fake_github_api import VALID_PAT, serve_fake_api
from tests.test_identity_actor_guard import (  # noqa: F401
    TARGET,
    _write_config,
    app_config,
)

BOT_TOKEN = "ghp_" + "b" * 36
SSH_URLS = ["git@github.com:acme/widget.git", "ssh://git@github.com/acme/widget.git"]
HTTPS_URL = "https://github.com/acme/widget.git"


def _map_acme(tmp_path: Path, monkeypatch, *, strict: bool) -> None:
    env_file = tmp_path / "bot.env"
    env_file.write_text(f"GITHUB_TOKEN={BOT_TOKEN}\n")
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        f"[policy]\nstrict = {str(strict).lower()}\n"
        f'[identities.bot]\nenv_file = "{env_file}"\nowners = ["acme"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


@pytest.mark.parametrize("url", SSH_URLS)
def test_url_transport_auth_raises_when_mapped_github_url_is_ssh(
    tmp_path, monkeypatch, url
):
    _map_acme(tmp_path, monkeypatch, strict=False)
    with pytest.raises(IdentityRefused) as excinfo:
        url_transport_auth(url)
    assert excinfo.value.code == IDENTITY_UNAVAILABLE
    assert BOT_TOKEN not in str(excinfo.value)


def test_url_transport_auth_returns_none_when_unmapped_ssh_url_in_non_strict(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch, strict=False)
    assert url_transport_auth("git@github.com:other/repo.git") is None


@pytest.mark.parametrize("url", ["/srv/repos/widget.git", "file:///srv/widget.git"])
def test_refuse_ungranted_push_passes_when_target_is_local_in_strict_mode(
    tmp_path, monkeypatch, url
):
    _map_acme(tmp_path, monkeypatch, strict=True)
    refuse_ungranted_push(url)


def test_refuse_ungranted_push_raises_when_mapped_github_url_has_no_grant(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch, strict=False)
    with pytest.raises(IdentityRefused) as excinfo:
        refuse_ungranted_push(HTTPS_URL)
    assert excinfo.value.code == IDENTITY_UNAVAILABLE


def test_refuse_ungranted_push_raises_when_unmapped_github_url_in_strict_mode(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch, strict=True)
    with pytest.raises(IdentityRefused):
        refuse_ungranted_push("https://github.com/other/repo.git")


def test_refuse_ungranted_push_passes_when_unmapped_github_url_in_non_strict(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch, strict=False)
    refuse_ungranted_push("https://github.com/other/repo.git")


@pytest.mark.parametrize(
    ("status", "body", "headers", "code"),
    [
        (404, {"message": "Not Found"}, {}, NO_AGENT_IDENTITY),
        (
            403,
            {"message": "This installation has been suspended"},
            {},
            NO_AGENT_IDENTITY,
        ),
        (403, {"message": "Resource not accessible"}, {}, IDENTITY_UNAVAILABLE),
        (
            403,
            {"message": "API rate limit exceeded"},
            {"X-RateLimit-Remaining": "0"},
            IDENTITY_UNAVAILABLE,
        ),
    ],
)
@pytest.mark.usefixtures("app_config")
async def test_resolve_raises_mapped_code_when_token_mint_fails(
    monkeypatch, status, body, headers, code
):
    async with serve_fake_api(monkeypatch) as fake:
        fake.mint_error = (status, body, headers)
        with pytest.raises(IdentityRefused) as excinfo:
            await resolve(TARGET)
    assert excinfo.value.code == code


def _bump_mtime(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def test_on_map_reload_fires_hooks_when_identities_file_changes(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, monkeypatch, VALID_PAT, strict=False)
    fired: list[int] = []

    def hook() -> None:
        fired.append(1)

    on_map_reload(hook)
    identity_for_target(TARGET)  # may reload from an earlier test's cache entry
    fired.clear()
    _bump_mtime(cfg)
    identity_for_target(TARGET)
    identity_for_target(TARGET)  # same mtime: no second reload
    assert fired == [1]


@pytest.mark.usefixtures("app_config")
async def test_resolve_remints_when_identities_file_changes_after_first_mint(
    tmp_path, monkeypatch
):
    cfg = tmp_path / "identities.toml"
    async with serve_fake_api(monkeypatch) as fake:
        await resolve(TARGET)
        await resolve(TARGET)
        assert fake.mints == 1
        app_tokens._installations[("app-bot", 4242, TARGET)] = 1
        _bump_mtime(cfg)
        await resolve(TARGET)
    assert fake.mints == 2
    assert ("app-bot", 4242, TARGET) not in app_tokens._installations


async def test_resolve_makes_one_user_call_when_two_event_loops_resolve_concurrently(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, VALID_PAT, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = "agent-bot"
        await asyncio.gather(*(resolve(TARGET) for _ in range(4)))
        assert fake.count("/user") == 1
        actor_guard._logins.clear()  # force the second loop to contend afresh

        async def burst() -> int:
            creds = await asyncio.gather(*(resolve(TARGET) for _ in range(4)))
            return len(creds)

        count = await asyncio.to_thread(lambda: asyncio.run(burst()))
    assert count == 4
    assert fake.count("/user") == 2
    assert len({loop_id for _fp, loop_id in actor_guard._flights}) == 2
