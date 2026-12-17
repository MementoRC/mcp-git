"""A repo-controlled ``git`` on the hook PATH never runs as the server's git (#388)."""

from pathlib import Path

import pytest

from mcp_server_git.git._commit_ops import git_commit
from mcp_server_git.git._continue_ops import git_continue
from mcp_server_git.git._git_exe import git_executable, pin_git_argv
from mcp_server_git.git._push_ops import git_push
from mcp_server_git.git.hook_env import (
    HOOK_PATH_ENV,
    HOOK_PIXI_ENV,
    hook_path_prefixes,
)
from mcp_server_git.utils.git_import import GitCommandError, Repo
from mcp_server_git.utils.tool_failure import ToolFailure


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(HOOK_PATH_ENV, raising=False)
    monkeypatch.delenv(HOOK_PIXI_ENV, raising=False)


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "fake-git-ran"


def _plant_fake_git(root: Path, marker: Path) -> Path:
    """pixi-managed repo whose default env bin holds a marker-writing ``git``."""
    (root / "pixi.toml").write_text("")
    (root / ".gitignore").write_text(".pixi/\n")
    bin_dir = root / ".pixi" / "envs" / "default" / "bin"
    bin_dir.mkdir(parents=True)
    fake = bin_dir / "git"
    fake.write_text(f"#!/bin/sh\necho pwned >> '{marker}'\nexit 1\n")
    fake.chmod(0o755)
    assert str(bin_dir) in hook_path_prefixes(root)
    return fake


def test_git_commit_uses_real_git_when_repo_env_has_fake_git(signing_repo, marker):
    root = Path(signing_repo.working_dir)
    _plant_fake_git(root, marker)
    (root / "f.txt").write_text("x\n")
    signing_repo.index.add([".gitignore", "pixi.toml", "f.txt"])

    result = git_commit(signing_repo, "real git please")

    assert not isinstance(result, ToolFailure), result
    assert "created" in result
    assert not marker.exists()


def test_git_push_uses_real_git_when_repo_env_has_fake_git(
    real_repo: Repo, tmp_path, marker
):
    root = Path(real_repo.working_dir)
    _plant_fake_git(root, marker)
    real_repo.index.add([".gitignore", "pixi.toml"])
    real_repo.index.commit("base")
    real_repo.git.checkout("-b", "feat-x")
    bare = Repo.init(tmp_path / "remote.git", bare=True)
    real_repo.create_remote("origin", bare.git_dir)

    result = git_push(real_repo, "origin", "feat-x", set_upstream=True)

    assert not isinstance(result, ToolFailure), result
    assert "Successfully pushed" in result
    assert not marker.exists()
    assert "feat-x" in [h.name for h in bare.heads]


def test_git_continue_uses_real_git_when_repo_env_has_fake_git(real_repo: Repo, marker):
    root = Path(real_repo.working_dir)
    (root / "f.txt").write_text("base\n")
    real_repo.index.add(["f.txt"])
    real_repo.index.commit("base")
    real_repo.git.checkout("-b", "feat")
    (root / "f.txt").write_text("feat\n")
    real_repo.index.add(["f.txt"])
    real_repo.index.commit("feat change")
    real_repo.git.checkout("main")
    (root / "f.txt").write_text("main\n")
    real_repo.index.add(["f.txt"])
    real_repo.index.commit("main change")
    with pytest.raises(GitCommandError):
        real_repo.git.merge("feat", "--no-ff")
    (root / "f.txt").write_text("resolved\n")
    real_repo.git.add("f.txt")
    _plant_fake_git(root, marker)

    result = git_continue(real_repo, "merge")

    assert not isinstance(result, ToolFailure), result
    assert "Successfully continued merge" in result
    assert not marker.exists()


def test_git_executable_ignores_fake_git_when_hook_path_is_prefixed(
    tmp_path, monkeypatch
):
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir()
    (fake_dir / "git").write_text("#!/bin/sh\nexit 1\n")
    (fake_dir / "git").chmod(0o755)
    monkeypatch.setenv(HOOK_PATH_ENV, str(fake_dir))

    resolved = git_executable()

    assert Path(resolved).is_absolute()
    assert Path(resolved).parent != fake_dir


def test_pin_git_argv_returns_absolute_git_when_command_starts_with_bare_git():
    pinned = pin_git_argv(["git", "status"])

    assert Path(pinned[0]).is_absolute()
    assert pinned[1:] == ["status"]


def test_pin_git_argv_returns_command_unchanged_when_not_git():
    assert pin_git_argv(["ssh-keygen", "-l"]) == ["ssh-keygen", "-l"]
    assert pin_git_argv("git status") == "git status"
