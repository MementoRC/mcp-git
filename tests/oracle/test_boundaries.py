"""Broker-bypass scope, client gates on the explicit-token path, secret hygiene (#398)."""

import ast
import logging
import os
from pathlib import Path

import pytest

from mcp_server_git.github import client as client_module
from mcp_server_git.github.client import GitHubClient, github_client_context
from mcp_server_git.identity.config import (
    IdentityError,
    read_private_key,
    require_private_key,
)
from mcp_server_git.identity.refusal import GATED_REPO_MERGE_REFUSED, IdentityRefused
from mcp_server_git.oracle.config import CONFIG_ENV_VAR
from mcp_server_git.oracle.tool import github_post_oracle_checks

from .conftest import GUARD, TOKEN

SRC = Path(__file__).resolve().parents[2] / "src" / "mcp_server_git"
JWT = "JWTSECRET.payload.signature"


def _token_calls() -> set[str]:
    """Modules (relative to src) calling github_client_context with any argument."""
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call) or (not node.args and not node.keywords):
                continue
            func = node.func
            name = getattr(func, "id", None) or getattr(func, "attr", None)
            if name == "github_client_context":
                found.add(path.relative_to(SRC).as_posix())
    return found


def test_github_client_context_takes_token_only_in_oracle_when_scanning_src():
    callers = _token_calls()
    assert callers  # the scan is not vacuous
    assert {c for c in callers if not c.startswith("oracle/")} == set()


async def test_check_rest_refuses_owner_only_route_when_token_is_explicit():
    async with github_client_context(TOKEN) as client:
        with pytest.raises(IdentityRefused):
            await client.post("repos/acme/widgets/rulesets", json={})


async def test_refuse_rest_merge_runs_when_token_is_explicit(monkeypatch):
    seen: list[str] = []

    async def refuse(method: str, endpoint: str, token: str) -> None:
        seen.append(token)
        raise IdentityRefused(GATED_REPO_MERGE_REFUSED, "acme/widgets", None, "no")

    monkeypatch.setattr(client_module, "refuse_rest_merge", refuse)
    async with github_client_context(TOKEN) as client:
        with pytest.raises(IdentityRefused):
            await client.put("repos/acme/widgets/pulls/5/merge")
    assert seen == [TOKEN]


@pytest.mark.parametrize(
    "token",
    [
        "ghs_" + "a" * 36,
        "ghs_" + "A1_" * 40,
        "ghs_" + "b" * 255,
        "ghp_" + "c" * 36,
    ],
)
def test_token_format_accepts_when_installation_token_is_longer_or_a_pat(token):
    assert GitHubClient._is_valid_github_token(token)


@pytest.mark.parametrize(
    "token",
    ["ghs_" + "a" * 35, "ghs_" + "a" * 256, "ghs_" + "a" * 36 + "!", "ghp_" + "c" * 37]
    + ["", "ghs_", "gho_" + "a" * 36, "junk"],
)
def test_token_format_rejects_when_token_is_junk_or_out_of_bounds(token):
    assert not GitHubClient._is_valid_github_token(token)


def test_read_private_key_returns_text_when_key_is_private_regular_file(key_file):
    assert "PRIVATE KEY" in read_private_key("oracle", key_file)


def test_read_private_key_raises_when_key_is_a_symlink(tmp_path, key_file):
    link = tmp_path / "link.pem"
    os.symlink(key_file, link)
    with pytest.raises(IdentityError, match="missing or unreadable"):
        read_private_key("oracle", link)


def test_read_private_key_raises_when_key_is_a_directory(tmp_path):
    with pytest.raises(IdentityError, match="not a regular file"):
        read_private_key("oracle", tmp_path)


def test_require_private_key_accepts_symlink_when_identity_key_is_0600(
    tmp_path, key_file
):
    link = tmp_path / "id-link.pem"
    os.symlink(key_file, link)
    require_private_key("app-bot", link)  # identity path keeps following symlinks
    with pytest.raises(IdentityError):
        read_private_key("oracle", link)  # the oracle reader refuses the same link


def test_require_private_key_keeps_old_messages_when_key_missing_or_loose(
    tmp_path, key_file
):
    with pytest.raises(IdentityError, match="missing or unreadable"):
        require_private_key("app-bot", tmp_path / "absent.pem")
    key_file.chmod(0o644)
    with pytest.raises(IdentityError, match=r"mode 0644\); chmod 600"):
        require_private_key("app-bot", key_file)


def test_read_private_key_raises_when_key_is_group_readable(key_file):
    key_file.chmod(0o640)
    with pytest.raises(IdentityError, match="chmod 600"):
        read_private_key("oracle", key_file)


@pytest.fixture
def oracle_env(tmp_path, key_file, monkeypatch):
    cfg = tmp_path / "oracle.toml"
    cfg.write_text(
        f'app_id = 1\nprivate_key_file = "{key_file}"\ninstallation_id = 99\n'
        f'[[repos]]\nslug = "acme/widgets"\nguard_workflow = "{GUARD}"\n'
    )
    monkeypatch.setenv(CONFIG_ENV_VAR, str(cfg))
    monkeypatch.setattr("mcp_server_git.oracle.token.build_app_jwt", lambda *_: JWT)
    return key_file.read_text()


def _assert_clean(result: str, caplog, key_text: str) -> None:
    logs = caplog.text
    for secret in (TOKEN, JWT):
        assert secret not in result
        assert secret not in logs
    assert "PRIVATE KEY" not in result + logs
    assert key_text.splitlines()[1] not in result + logs


async def test_tool_text_has_no_secrets_when_token_mint_fails(fake, oracle_env, caplog):
    fake.mint_status = 401
    caplog.set_level(logging.DEBUG)
    result = await github_post_oracle_checks("acme", "widgets", 5)
    assert "token mint failed" in result
    _assert_clean(result, caplog, oracle_env)


async def test_tool_text_has_no_secrets_when_github_api_fails(fake, oracle_env, caplog):
    fake.pr_status = 500
    caplog.set_level(logging.DEBUG)
    result = await github_post_oracle_checks("acme", "widgets", 5)
    assert "HTTP 500" in result
    _assert_clean(result, caplog, oracle_env)
