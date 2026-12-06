"""Credential broker, policy and typed refusals (issue #362, PR 1a part 1).

Real TOML and env files in ``tmp_path``; no boundary mocks.
"""

import asyncio
import logging
import os
from pathlib import Path

import pytest

from mcp_server_git.github.client import get_github_client, github_client_context
from mcp_server_git.identity import IdentityError, IdentityRefused, identity_scope
from mcp_server_git.identity.broker import resolve
from mcp_server_git.identity.credential import Credential
from mcp_server_git.identity.policy import current_policy, init_policy, is_strict
from mcp_server_git.identity.refusal import unavailable
from mcp_server_git.lean.meta_tools import _validate_and_run
from mcp_server_git.utils.tool_failure import ToolFailure

ENV_TOKEN = "ghp_" + "e" * 36
REPO_TOKEN = "ghp_" + "r" * 36
OWNER_TOKEN = "ghp_" + "o" * 36
DEFAULT_TOKEN = "ghp_" + "d" * 36

IDENTITIES = """
[identities.repo-bot]
env_file = "{repo}"
repos = ["Acme/pilot"]

[identities.owner-bot]
env_file = "{owner}"
owners = ["acme"]

[identities.default-bot]
env_file = "{default}"
default = true
"""


def _env_file(tmp_path: Path, name: str, token: str | None) -> Path:
    path = tmp_path / f"{name}.env"
    path.write_text(f"GITHUB_TOKEN={token}\n" if token else "OTHER=1\n")
    return path


def _write_config(tmp_path: Path, monkeypatch, body: str) -> Path:
    cfg = tmp_path / "identities.toml"
    cfg.write_text(body)
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    return cfg


def _touch_newer(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))


@pytest.fixture
def full_config(tmp_path, monkeypatch):
    body = IDENTITIES.format(
        repo=_env_file(tmp_path, "repo", REPO_TOKEN),
        owner=_env_file(tmp_path, "owner", OWNER_TOKEN),
        default=_env_file(tmp_path, "default", DEFAULT_TOKEN),
    )
    return _write_config(tmp_path, monkeypatch, body)


@pytest.fixture
def planted_env_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", ENV_TOKEN)


@pytest.mark.parametrize(
    ("target", "identity", "token"),
    [
        ("acme/pilot", "repo-bot", REPO_TOKEN),
        ("ACME/Pilot", "repo-bot", REPO_TOKEN),
        ("acme/other", "owner-bot", OWNER_TOKEN),
        ("acme", "owner-bot", OWNER_TOKEN),
        ("stranger/repo", "default-bot", DEFAULT_TOKEN),
        ("stranger", "default-bot", DEFAULT_TOKEN),
        (None, "default-bot", DEFAULT_TOKEN),
    ],
)
def test_resolve_returns_mapped_credential_when_target_matches(
    full_config, planted_env_token, target, identity, token
):
    credential = asyncio.run(resolve(target))
    assert (credential.identity, credential.token) == (identity, token)
    assert credential.expires_at is None
    assert len(credential.fingerprint) == 64


@pytest.mark.parametrize("strict_line", ["strict = true", "strict = false"])
def test_resolve_prefers_mapping_over_env_token_when_policy_set(
    tmp_path, monkeypatch, planted_env_token, strict_line
):
    body = IDENTITIES.format(
        repo=_env_file(tmp_path, "repo", REPO_TOKEN),
        owner=_env_file(tmp_path, "owner", OWNER_TOKEN),
        default=_env_file(tmp_path, "default", DEFAULT_TOKEN),
    )
    _write_config(tmp_path, monkeypatch, f"[policy]\n{strict_line}\n{body}")
    assert asyncio.run(resolve("acme/pilot")).token == REPO_TOKEN


def test_resolve_refuses_when_strict_and_no_identity_despite_planted_env_token(
    tmp_path, monkeypatch, planted_env_token
):
    repo = _env_file(tmp_path, "repo", REPO_TOKEN)
    _write_config(
        tmp_path,
        monkeypatch,
        f'[policy]\nstrict = true\n[identities.r]\nenv_file = "{repo}"\n'
        'repos = ["acme/pilot"]\n',
    )
    with pytest.raises(IdentityRefused) as excinfo:
        asyncio.run(resolve("stranger/repo"))
    assert excinfo.value.code == "NO_AGENT_IDENTITY"
    assert excinfo.value.target == "stranger/repo"
    assert ENV_TOKEN not in str(excinfo.value)


def test_is_strict_returns_false_when_config_file_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(tmp_path / "absent.toml"))
    assert is_strict() is False


def test_resolve_refuses_untargeted_call_when_strict_and_no_default(
    tmp_path, monkeypatch, planted_env_token
):
    _write_config(tmp_path, monkeypatch, "[policy]\nstrict = true\n")
    with pytest.raises(IdentityRefused) as excinfo:
        asyncio.run(resolve(None))
    assert excinfo.value.code == "NO_AGENT_IDENTITY"


def test_resolve_uses_legacy_env_token_when_policy_absent(
    tmp_path, monkeypatch, planted_env_token
):
    _write_config(tmp_path, monkeypatch, "")
    credential = asyncio.run(resolve("stranger/repo"))
    assert credential.token == ENV_TOKEN
    assert credential.identity == "legacy-env"


def test_resolve_refuses_when_non_strict_and_no_env_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(tmp_path / "absent.toml"))
    with pytest.raises(IdentityRefused, match="GitHub token not configured"):
        asyncio.run(resolve(None))


def test_resolve_raises_identity_unavailable_when_env_file_missing(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        f'[identities.r]\nenv_file = "{tmp_path / "gone.env"}"\nrepos = ["a/b"]\n',
    )
    with pytest.raises(IdentityRefused) as excinfo:
        asyncio.run(resolve("a/b"))
    assert excinfo.value.code == "IDENTITY_UNAVAILABLE"
    assert "gone.env" in excinfo.value.hint


def test_unavailable_returns_typed_failure_when_identity_error_raised(
    tmp_path, monkeypatch
):
    _write_config(tmp_path, monkeypatch, "not [valid toml")
    with pytest.raises(IdentityError) as excinfo:
        with identity_scope({"repo_owner": "a", "repo_name": "b"}):
            pass
    refusal = unavailable(excinfo.value, "a/b")
    assert refusal.code == "IDENTITY_UNAVAILABLE"
    failure = refusal.as_failure()
    assert isinstance(failure, ToolFailure)
    assert failure.startswith("IDENTITY_UNAVAILABLE target=a/b")


def test_validate_and_run_returns_failure_envelope_when_identity_unavailable(
    tmp_path, monkeypatch
):
    _write_config(
        tmp_path,
        monkeypatch,
        f'[identities.r]\nenv_file = "{tmp_path / "gone.env"}"\nrepos = ["a/b"]\n',
    )

    class _Def:
        implementation = staticmethod(lambda **_: "ran")
        schema = {"type": "object"}
        relative_path_params: frozenset = frozenset()

    class _Iface:
        _schema_cache: dict = {}

        def _validate_path_parameters(self, *_a, **_k):
            return None

    envelope = asyncio.run(
        _validate_and_run(_Iface(), "t", _Def(), {"repo_owner": "a", "repo_name": "b"})
    )
    assert envelope["status"] == "error"
    assert "IDENTITY_UNAVAILABLE" in envelope["error"]


def test_resolve_raises_identity_unavailable_when_two_defaults_configured(
    tmp_path, monkeypatch
):
    a, b = _env_file(tmp_path, "a", REPO_TOKEN), _env_file(tmp_path, "b", OWNER_TOKEN)
    _write_config(
        tmp_path,
        monkeypatch,
        f'[identities.a]\nenv_file = "{a}"\ndefault = true\n'
        f'[identities.b]\nenv_file = "{b}"\ndefault = true\n',
    )
    with pytest.raises(IdentityRefused, match="default = true"):
        asyncio.run(resolve(None))


@pytest.mark.parametrize(("start", "edited"), [("true", "false"), ("false", "true")])
def test_current_policy_keeps_startup_strict_when_file_edited_after_start(
    tmp_path, monkeypatch, caplog, start, edited
):
    cfg = _write_config(tmp_path, monkeypatch, f"[policy]\nstrict = {start}\n")
    assert init_policy().strict is (start == "true")
    cfg.write_text(f"[policy]\nstrict = {edited}\n")
    _touch_newer(cfg)
    with caplog.at_level(logging.WARNING, logger="mcp_server_git.identity.policy"):
        assert current_policy().strict is (start == "true")
        assert is_strict() is (start == "true")
    assert "restart the server" in caplog.text


def test_current_policy_reloads_owner_logins_when_mtime_changes(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, monkeypatch, '[policy]\nowner_logins = ["Me"]\n')
    assert current_policy().owner_logins == {"me"}
    cfg.write_text('[policy]\nowner_logins = ["me", "my-alt"]\n')
    _touch_newer(cfg)
    assert current_policy().owner_logins == {"me", "my-alt"}


def test_credential_repr_hides_token_when_formatted():
    credential = Credential.for_token(REPO_TOKEN, "bot")
    for text in (repr(credential), str(credential), f"{credential}"):
        assert REPO_TOKEN not in text
        assert "bot" in text


def test_github_client_context_raises_refusal_when_strict_and_env_token_planted(
    tmp_path, monkeypatch, planted_env_token
):
    _write_config(tmp_path, monkeypatch, "[policy]\nstrict = true\n")

    async def run() -> None:
        async with github_client_context():
            raise AssertionError("must not yield a client")

    with pytest.raises(IdentityRefused) as excinfo:
        asyncio.run(run())
    assert excinfo.value.code == "NO_AGENT_IDENTITY"


def test_get_github_client_raises_refusal_when_strict_and_env_token_planted(
    tmp_path, monkeypatch, planted_env_token
):
    _write_config(tmp_path, monkeypatch, "[policy]\nstrict = true\n")
    with pytest.raises(IdentityRefused):
        get_github_client()


def test_github_client_context_uses_scoped_identity_token_when_target_mapped(
    full_config, planted_env_token
):
    async def run() -> str:
        with identity_scope({"repo_owner": "acme", "repo_name": "pilot"}):
            async with github_client_context() as client:
                return client.token

    assert asyncio.run(run()) == REPO_TOKEN


def test_github_client_context_uses_env_token_when_non_strict_and_unmapped(
    tmp_path, monkeypatch, planted_env_token
):
    _write_config(tmp_path, monkeypatch, "")

    async def run() -> str:
        async with github_client_context() as client:
            return client.token

    assert asyncio.run(run()) == ENV_TOKEN


def test_resolve_raises_identity_unavailable_when_repo_mapped_to_two_identities(
    tmp_path, monkeypatch
):
    a, b = _env_file(tmp_path, "a", REPO_TOKEN), _env_file(tmp_path, "b", OWNER_TOKEN)
    _write_config(
        tmp_path,
        monkeypatch,
        f'[identities.a]\nenv_file = "{a}"\nrepos = ["acme/pilot"]\n'
        f'[identities.b]\nenv_file = "{b}"\nrepos = ["Acme/Pilot"]\n',
    )
    with pytest.raises(IdentityRefused, match="listed under both identities"):
        asyncio.run(resolve("acme/pilot"))


def test_get_github_client_uses_owner_identity_when_strict_and_owner_mapped(
    tmp_path, monkeypatch, planted_env_token
):
    owner = _env_file(tmp_path, "owner", OWNER_TOKEN)
    _write_config(
        tmp_path,
        monkeypatch,
        f'[policy]\nstrict = true\n[identities.o]\nenv_file = "{owner}"\n'
        'owners = ["acme"]\n',
    )
    init_policy()

    async def run() -> str | None:
        with identity_scope({"repo_owner": "acme", "repo_name": "x"}):
            client = get_github_client()
            assert client is not None
            token = client.token
            await client.session.close()
            return token

    assert asyncio.run(run()) == OWNER_TOKEN
