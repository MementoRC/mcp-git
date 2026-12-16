"""git_push finds pre-push hook tools in the repo's pixi envs (#388)."""

import shutil
from pathlib import Path

import pytest

from mcp_server_git.git._push_ops import git_push
from mcp_server_git.git.hook_env import HOOK_PATH_ENV, HOOK_PIXI_ENV
from mcp_server_git.utils.git_import import Repo
from mcp_server_git.utils.tool_failure import ToolFailure

TOOL = "fake-prepush"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(HOOK_PATH_ENV, raising=False)
    monkeypatch.delenv(HOOK_PIXI_ENV, raising=False)


@pytest.fixture
def pushable_repo(real_repo: Repo, tmp_path: Path) -> Repo:
    root = Path(real_repo.working_dir)
    (root / "pixi.toml").write_text("")
    (root / ".gitignore").write_text(".pixi/\n")
    real_repo.index.add([".gitignore", "pixi.toml"])
    real_repo.index.commit("base")
    real_repo.git.checkout("-b", "feat-x")
    bare = Repo.init(tmp_path / "remote.git", bare=True)
    real_repo.create_remote("origin", bare.git_dir)
    tool_dir = root / ".pixi" / "envs" / "dev" / "bin"
    tool_dir.mkdir(parents=True)
    tool = tool_dir / TOOL
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    hook = root / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\n{TOOL}\n")
    hook.chmod(0o755)
    return real_repo


def test_git_push_succeeds_when_pre_push_tool_only_in_dev_pixi_env(pushable_repo):
    result = git_push(pushable_repo, "origin", "feat-x", set_upstream=True)

    assert not isinstance(result, ToolFailure), result
    assert "Successfully pushed" in result


def test_git_push_reports_hook_env_missing_tool_when_env_dir_removed(pushable_repo):
    shutil.rmtree(Path(pushable_repo.working_dir) / ".pixi")

    result = git_push(pushable_repo, "origin", "feat-x", set_upstream=True)

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result
    assert "PATH prefixes tried" in result
