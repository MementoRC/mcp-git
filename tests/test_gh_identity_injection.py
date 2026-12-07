"""gh subprocesses get the broker token and nothing ambient (#362, invariant 4).

A fake ``gh`` script on PATH records its argv and environment; identity maps,
env files and the repo are real files in ``tmp_path``.
"""

import os
import tempfile
from pathlib import Path

import git
import pytest

from mcp_server_git.github.cli import gh_close_pr
from mcp_server_git.identity.policy import reset_policy
from mcp_server_git.utils.tool_failure import ToolFailure

IDENTITY_TOKEN = "ghp_" + "i" * 36
OWNER_TOKEN = "ghp_" + "o" * 36
REPO_ENV_TOKEN = "ghp_" + "r" * 36

FAKE_GH = """#!/bin/sh
echo invoked > "{rec}/invoked"
printf '%s\\n' "$@" > "{rec}/args"
env > "{rec}/env"
if [ -n "$GH_CONFIG_DIR" ]; then
  echo "$GH_CONFIG_DIR" > "{rec}/config_dir"
  ls -A "$GH_CONFIG_DIR" > "{rec}/config_listing"
fi
echo "owner token {owner}"
"""


@pytest.fixture
def rec(tmp_path: Path) -> Path:
    path = tmp_path / "rec"
    path.mkdir()
    return path


@pytest.fixture
def fake_gh(tmp_path: Path, rec: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "gh"
    script.write_text(FAKE_GH.format(rec=rec, owner=OWNER_TOKEN))
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return script


@pytest.fixture
def repo(tmp_path: Path) -> str:
    path = tmp_path / "work"
    repo = git.Repo.init(path)
    repo.create_remote("origin", "https://github.com/acme/pilot.git")
    (path / ".env").write_text(f"GITHUB_TOKEN={REPO_ENV_TOKEN}\n")
    return str(path)


def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str) -> None:
    env_file = tmp_path / "bot.env"
    env_file.write_text(f"GITHUB_TOKEN={IDENTITY_TOKEN}\n")
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        f'{policy}[identities.bot]\nenv_file = "{env_file}"\nrepos = ["acme/pilot"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def _recorded_env(rec: Path) -> dict[str, str]:
    lines = (rec / "env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


@pytest.mark.parametrize("policy", ["", "[policy]\nstrict = true\n"])
async def test_gh_close_pr_passes_identity_token_when_repo_mapped(
    tmp_path, monkeypatch, fake_gh, rec, repo, policy
):
    _config(tmp_path, monkeypatch, policy)
    monkeypatch.setenv("GITHUB_TOKEN", OWNER_TOKEN)
    monkeypatch.setenv("GH_TOKEN", OWNER_TOKEN)

    result = await gh_close_pr(repo, 7)

    env = _recorded_env(rec)
    assert result == "✅ Pull request #7 closed successfully"
    assert (rec / "args").read_text().split() == ["pr", "close", "7"]
    assert env["GH_TOKEN"] == IDENTITY_TOKEN
    assert "GITHUB_TOKEN" not in env
    assert OWNER_TOKEN not in "".join(env.values())


async def test_gh_close_pr_uses_empty_config_dir_when_identity_token_injected(
    tmp_path, monkeypatch, fake_gh, rec, repo
):
    _config(tmp_path, monkeypatch, "")
    home_config = tmp_path / "home-gh"
    monkeypatch.setenv("GH_CONFIG_DIR", str(home_config))

    await gh_close_pr(repo, 7)

    config_dir = Path((rec / "config_dir").read_text().strip())
    assert config_dir != home_config
    assert config_dir.parent == Path(tempfile.gettempdir())
    assert (rec / "config_listing").read_text() == ""
    assert not config_dir.exists()


async def test_gh_close_pr_refuses_before_spawn_when_strict_and_no_identity(
    tmp_path, monkeypatch, fake_gh, rec, repo
):
    other = tmp_path / "other.env"
    other.write_text(f"GITHUB_TOKEN={IDENTITY_TOKEN}\n")
    cfg = tmp_path / "strict.toml"
    cfg.write_text(
        f'[policy]\nstrict = true\n[identities.x]\nenv_file = "{other}"\n'
        'repos = ["elsewhere/repo"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    monkeypatch.setenv("GITHUB_TOKEN", OWNER_TOKEN)
    monkeypatch.setenv("GH_TOKEN", OWNER_TOKEN)
    # The repo fixture's git calls already pinned the (non-strict) startup policy.
    reset_policy()

    result = await gh_close_pr(repo, 7)

    assert isinstance(result, ToolFailure)
    assert result.startswith("NO_AGENT_IDENTITY target=acme/pilot")
    assert not (rec / "invoked").exists()
    assert OWNER_TOKEN not in result
    assert REPO_ENV_TOKEN not in result


async def test_gh_close_pr_uses_env_token_when_non_strict_and_no_identity(
    tmp_path, monkeypatch, fake_gh, rec, repo
):
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(tmp_path / "absent.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", OWNER_TOKEN)

    await gh_close_pr(repo, 7)

    env = _recorded_env(rec)
    assert env["GH_TOKEN"] == OWNER_TOKEN
    assert "GITHUB_TOKEN" not in env
    assert (rec / "config_listing").read_text() == ""


async def test_gh_close_pr_runs_gh_ambient_when_non_strict_and_no_token(
    tmp_path, monkeypatch, fake_gh, rec, repo
):
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(tmp_path / "absent.toml"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GH_CONFIG_DIR", raising=False)

    result = await gh_close_pr(repo, 7)

    env = _recorded_env(rec)
    assert result == "✅ Pull request #7 closed successfully"
    assert "GH_TOKEN" not in env
    assert "GH_CONFIG_DIR" not in env
