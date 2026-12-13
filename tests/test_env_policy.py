"""Env scrub and child-env builder (#362 PR 1a part 2)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from mcp_server_git.git._commit_runner import run_commit_process
from mcp_server_git.git._stash_ops import _run_git
from mcp_server_git.identity.env_policy import (
    CHILD_STRIP,
    SERVER_SCRUB,
    build_child_env,
    scrub_server_env,
)

PLANTED_GIT_CONFIG = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "core.hooksPath",
    "GIT_CONFIG_VALUE_0": "/evil",
    "GIT_CONFIG_PARAMETERS": "'core.hooksPath=/evil'",
}


def _set_policy(tmp_path: Path, monkeypatch, strict: bool) -> None:
    cfg = tmp_path / "identities.toml"
    cfg.write_text(f"[policy]\nstrict = {'true' if strict else 'false'}\n")
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def _plant_secrets(monkeypatch) -> None:
    for name in (*CHILD_STRIP, "SSH_AUTH_SOCK", *PLANTED_GIT_CONFIG):
        monkeypatch.setenv(name, PLANTED_GIT_CONFIG.get(name, "secret"))


def _stub_git(tmp_path: Path, monkeypatch) -> Path:
    """Put a ``git`` on PATH that dumps its env to a file, then runs real git."""
    real_git = shutil.which("git")
    dump = tmp_path / "env.dump"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "git"
    stub.write_text(f'#!/bin/sh\nenv > "{dump}"\nexec "{real_git}" "$@"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return dump


def _dumped_names(dump: Path) -> set[str]:
    return {
        line.split("=", 1)[0] for line in dump.read_text().splitlines() if "=" in line
    }


@pytest.fixture
def repo_dir(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return repo


def test_scrub_server_env_removes_tokens_keeps_azure_and_ssh_when_strict(
    tmp_path, monkeypatch
):
    _set_policy(tmp_path, monkeypatch, strict=True)
    _plant_secrets(monkeypatch)
    removed = scrub_server_env()
    assert sorted(removed) == sorted(SERVER_SCRUB)
    assert not any(name in os.environ for name in SERVER_SCRUB)
    assert os.environ["AZURE_DEVOPS_TOKEN"] == "secret"
    assert os.environ["SSH_AUTH_SOCK"] == "secret"


def test_scrub_server_env_leaves_env_untouched_when_non_strict(tmp_path, monkeypatch):
    _set_policy(tmp_path, monkeypatch, strict=False)
    _plant_secrets(monkeypatch)
    before = dict(os.environ)
    assert scrub_server_env() == []
    assert dict(os.environ) == before


def test_build_child_env_strips_lists_and_git_config_when_strict(tmp_path, monkeypatch):
    _set_policy(tmp_path, monkeypatch, strict=True)
    _plant_secrets(monkeypatch)
    env = build_child_env(extra={"GIT_EDITOR": "true"})
    for name in (*CHILD_STRIP, "SSH_AUTH_SOCK", *PLANTED_GIT_CONFIG):
        assert name not in env
    assert env["GIT_EDITOR"] == "true"
    assert "PATH" in env


def test_build_child_env_keeps_ssh_auth_sock_when_signing(tmp_path, monkeypatch):
    _set_policy(tmp_path, monkeypatch, strict=True)
    _plant_secrets(monkeypatch)
    env = build_child_env(signing=True)
    assert env["SSH_AUTH_SOCK"] == "secret"
    assert "GITHUB_TOKEN" not in env


def test_build_child_env_passes_everything_through_when_non_strict(
    tmp_path, monkeypatch
):
    _set_policy(tmp_path, monkeypatch, strict=False)
    _plant_secrets(monkeypatch)
    env = build_child_env(extra={"X": "1"})
    assert env == {**os.environ, "X": "1"}


def test_stash_run_git_child_lacks_stripped_vars_when_strict(
    tmp_path, monkeypatch, repo_dir
):
    _set_policy(tmp_path, monkeypatch, strict=True)
    _plant_secrets(monkeypatch)
    dump = _stub_git(tmp_path, monkeypatch)
    _run_git(["status"], str(repo_dir))
    names = _dumped_names(dump)
    for name in (*CHILD_STRIP, "SSH_AUTH_SOCK", *PLANTED_GIT_CONFIG):
        assert name not in names


def test_commit_child_keeps_only_ssh_auth_sock_of_stripped_vars_when_strict(
    tmp_path, monkeypatch, repo_dir
):
    _set_policy(tmp_path, monkeypatch, strict=True)
    _plant_secrets(monkeypatch)
    subprocess.run(["git", "config", "gpg.format", "ssh"], cwd=repo_dir, check=True)
    dump = _stub_git(tmp_path, monkeypatch)
    run_commit_process(["git", "commit", "--allow-empty", "-m", "x"], str(repo_dir))
    names = _dumped_names(dump)
    assert "SSH_AUTH_SOCK" in names
    for name in (*CHILD_STRIP, *PLANTED_GIT_CONFIG):
        assert name not in names


def test_stash_run_git_child_inherits_everything_when_non_strict(
    tmp_path, monkeypatch, repo_dir
):
    _set_policy(tmp_path, monkeypatch, strict=False)
    _plant_secrets(monkeypatch)
    dump = _stub_git(tmp_path, monkeypatch)
    _run_git(["status"], str(repo_dir))
    names = _dumped_names(dump)
    assert {"GITHUB_TOKEN", "SSH_AUTH_SOCK", "GIT_CONFIG_COUNT"} <= names
