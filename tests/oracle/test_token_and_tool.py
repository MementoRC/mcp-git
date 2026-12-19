"""Token narrowing and the MCP tool (#398)."""

from mcp_server_git.oracle.config import CONFIG_ENV_VAR
from mcp_server_git.oracle.token import ORACLE_PERMISSIONS, mint_oracle_token
from mcp_server_git.oracle.tool import github_post_oracle_checks

from .conftest import GUARD, TOKEN


async def test_mint_oracle_token_sends_one_repo_and_permissions_when_minting(
    fake, oracle_config
):
    token = await mint_oracle_token(oracle_config, "acme", "widgets")

    assert token == TOKEN
    assert fake.mint_bodies == [
        {"repositories": ["widgets"], "permissions": ORACLE_PERMISSIONS}
    ]
    assert ORACLE_PERMISSIONS == {
        "checks": "write",
        "pull_requests": "read",
        "contents": "read",
        "actions": "write",
        "administration": "read",
    }


async def test_github_post_oracle_checks_refuses_when_repo_not_listed(
    fake, tmp_path, key_file, monkeypatch
):
    cfg = tmp_path / "oracle.toml"
    cfg.write_text(
        f'app_id = 1\nprivate_key_file = "{key_file}"\n'
        f'[[repos]]\nslug = "acme/widgets"\nguard_workflow = "{GUARD}"\n'
    )
    monkeypatch.setenv(CONFIG_ENV_VAR, str(cfg))

    result = await github_post_oracle_checks("acme", "other", 5)

    assert "not configured" in result
    assert fake.mint_bodies == []


async def test_github_post_oracle_checks_posts_when_gates_pass(
    fake, tmp_path, key_file, monkeypatch
):
    cfg = tmp_path / "oracle.toml"
    cfg.write_text(
        f'app_id = 1\nprivate_key_file = "{key_file}"\ninstallation_id = 99\n'
        f'[[repos]]\nslug = "acme/widgets"\nguard_workflow = "{GUARD}"\n'
    )
    monkeypatch.setenv(CONFIG_ENV_VAR, str(cfg))

    result = await github_post_oracle_checks("acme", "widgets", 5)

    assert result.startswith("✅")
    assert len(fake.posts) == 3
