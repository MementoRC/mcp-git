"""SSH_AUTH_SOCK reaches hooks only for gpg.format=ssh signing (#372 item 1)."""

import subprocess
from pathlib import Path

import pytest

from mcp_server_git.git._git_env import git_env
from mcp_server_git.identity.ssh_signing import ssh_signing_format

SOCK = "/run/agent.sock"


@pytest.fixture(autouse=True)
def _strict_with_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "identities.toml"
    cfg.write_text("[policy]\nstrict = true\n")
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    monkeypatch.setenv("SSH_AUTH_SOCK", SOCK)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _repo(tmp_path: Path, gpg_format: str | None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    if gpg_format is not None:
        subprocess.run(
            ["git", "config", "gpg.format", gpg_format], cwd=repo, check=True
        )
    return repo


def test_git_env_keeps_socket_for_commit_when_format_is_ssh(tmp_path):
    repo = _repo(tmp_path, "ssh")
    env = git_env(["git", "commit", "-m", "x"], cwd=repo)
    assert env["SSH_AUTH_SOCK"] == SOCK


def test_git_env_keeps_socket_for_c_option_when_format_is_ssh(tmp_path):
    repo = _repo(tmp_path, "ssh")
    env = git_env(["git", "-C", str(repo), "commit", "-m", "x"])
    assert env["SSH_AUTH_SOCK"] == SOCK


@pytest.mark.parametrize("fmt", ["openpgp", "x509", None])
def test_git_env_drops_socket_for_commit_when_format_is_not_ssh(tmp_path, fmt):
    repo = _repo(tmp_path, fmt)
    env = git_env(["git", "commit", "-m", "x"], cwd=repo)
    assert "SSH_AUTH_SOCK" not in env


def test_git_env_drops_socket_for_commit_when_repo_is_unknown(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = git_env(["git", "commit", "-m", "x"])
    assert "SSH_AUTH_SOCK" not in env


def test_git_env_keeps_socket_for_relative_c_option_when_format_is_ssh(
    tmp_path, monkeypatch
):
    _repo(tmp_path, "ssh")
    monkeypatch.chdir(tmp_path)
    env = git_env(["git", "-C", "repo", "commit", "-m", "x"])
    assert env["SSH_AUTH_SOCK"] == SOCK


def test_git_env_keeps_socket_for_commit_when_c_override_is_ssh(tmp_path):
    repo = _repo(tmp_path, "openpgp")
    env = git_env(["git", "-c", "gpg.format=ssh", "commit", "-m", "x"], cwd=repo)
    assert env["SSH_AUTH_SOCK"] == SOCK


def test_git_env_drops_socket_for_commit_when_c_override_is_not_ssh(tmp_path):
    repo = _repo(tmp_path, "ssh")
    env = git_env(["git", "-c", "gpg.format=openpgp", "commit", "-m", "x"], cwd=repo)
    assert "SSH_AUTH_SOCK" not in env


def test_git_env_drops_socket_for_commit_when_dir_is_not_a_repo(tmp_path):
    env = git_env(["git", "commit", "-m", "x"], cwd=tmp_path / "missing")
    assert "SSH_AUTH_SOCK" not in env


def test_git_env_drops_socket_for_status_when_format_is_ssh(tmp_path):
    repo = _repo(tmp_path, "ssh")
    env = git_env(["git", "status"], cwd=repo)
    assert "SSH_AUTH_SOCK" not in env


def test_ssh_signing_format_returns_false_when_git_is_missing(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "ssh")
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert ssh_signing_format(repo) is False


def test_ssh_signing_format_returns_false_when_path_is_none():
    assert ssh_signing_format(None) is False
