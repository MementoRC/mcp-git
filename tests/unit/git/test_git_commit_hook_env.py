"""git_commit finds hook tools in the repo's pixi envs (#388)."""

import shutil
from pathlib import Path

import pytest

from mcp_server_git.git._commit_ops import git_commit
from mcp_server_git.git.hook_env import HOOK_PATH_ENV, HOOK_PIXI_ENV
from mcp_server_git.utils.tool_failure import ToolFailure

TOOL = "fake-precommit"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(HOOK_PATH_ENV, raising=False)
    monkeypatch.delenv(HOOK_PIXI_ENV, raising=False)


def _install_tool(root: Path, env: str, exit_code: int) -> Path:
    bin_dir = root / ".pixi" / "envs" / env / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    tool = bin_dir / TOOL
    tool.write_text(f"#!/bin/sh\necho 'tool says hi' >&2\nexit {exit_code}\n")
    tool.chmod(0o755)
    return bin_dir


def _prepare(repo, tool_env: str | None, exit_code: int = 0) -> Path:
    root = Path(repo.working_dir)
    (root / "pixi.toml").write_text("")
    (root / ".gitignore").write_text(".pixi/\n")
    repo.index.add([".gitignore", "pixi.toml"])
    repo.index.commit("base")
    (root / ".pixi" / "envs" / "default" / "bin").mkdir(parents=True, exist_ok=True)
    if tool_env:
        _install_tool(root, tool_env, exit_code)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\n{TOOL}\n")
    hook.chmod(0o755)
    (root / "f.txt").write_text("x\n")
    repo.index.add(["f.txt"])
    return root


def test_git_commit_succeeds_when_hook_tool_only_in_default_pixi_env(signing_repo):
    _prepare(signing_repo, "default")

    result = git_commit(signing_repo, "with tool")

    assert not isinstance(result, ToolFailure), result
    assert "created" in result


def test_git_commit_succeeds_when_hook_tool_only_in_dev_env_and_default_lacks_it(
    signing_repo,
):
    _prepare(signing_repo, "dev")

    result = git_commit(signing_repo, "with tool")

    assert not isinstance(result, ToolFailure), result


def test_git_commit_reports_hook_env_missing_tool_when_env_dir_removed(signing_repo):
    root = _prepare(signing_repo, "default")
    shutil.rmtree(root / ".pixi")

    result = git_commit(signing_repo, "no tool")

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result
    assert "PATH prefixes tried" in result
    assert "may have rejected" not in result


def test_git_commit_reports_generic_rejection_when_hook_tool_exits_nonzero(
    signing_repo,
):
    _prepare(signing_repo, "default", exit_code=1)

    result = git_commit(signing_repo, "rejected")

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" not in result
    assert "may have rejected" in result
