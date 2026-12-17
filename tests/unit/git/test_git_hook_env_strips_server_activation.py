"""Hooks do not inherit the server's own pixi/conda activation (#396)."""

import os
from pathlib import Path

import pytest

from mcp_server_git.git import hook_env
from mcp_server_git.git._commit_ops import git_commit
from mcp_server_git.git._git_exe import git_executable
from mcp_server_git.git._push_ops import git_push
from mcp_server_git.git._rebase_ops import git_merge, git_rebase
from mcp_server_git.git.hook_env import (
    HOOK_PATH_ENV,
    HOOK_PIXI_ENV,
    hook_path_env,
    strip_server_activation,
)
from mcp_server_git.utils.git_import import Repo
from mcp_server_git.utils.tool_failure import ToolFailure

FAKE_ENV = Path("/srv/fake/.pixi/envs/default")
FAKE_BIN = str(FAKE_ENV / "bin")


@pytest.fixture(autouse=True)
def server_activation(tmp_path, monkeypatch):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(HOOK_PATH_ENV, raising=False)
    monkeypatch.delenv(HOOK_PIXI_ENV, raising=False)
    monkeypatch.setenv("PIXI_WORKSPACE_MANIFEST", "/srv/fake/pyproject.toml")
    monkeypatch.setenv("PIXI_ENVIRONMENT_NAME", "default")
    monkeypatch.setenv("CONDA_PREFIX", str(FAKE_ENV))
    monkeypatch.setenv("CONDA_SHLVL", "1")
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Someone")
    monkeypatch.setattr(hook_env, "_SERVER_ENV_ROOTS", (FAKE_ENV,))


@pytest.fixture
def dump(tmp_path: Path) -> Path:
    return tmp_path / "hook-env.txt"


def _prepare(repo: Repo, hook_name: str, dump: Path) -> Path:
    root = Path(repo.working_dir)
    (root / "pixi.toml").write_text("")
    (root / ".gitignore").write_text(".pixi/\n")
    (root / "f.txt").write_text("base\n")
    repo.index.add([".gitignore", "pixi.toml", "f.txt"])
    repo.index.commit("base")
    (root / ".pixi" / "envs" / "dev" / "bin").mkdir(parents=True)
    hook = root / ".git" / "hooks" / hook_name
    hook.write_text(f"#!/bin/sh\nenv > '{dump}'\nexit 0\n")
    hook.chmod(0o755)
    return root


def _seen(dump: Path) -> dict[str, str]:
    assert dump.exists(), "hook did not run"
    pairs = (line.partition("=") for line in dump.read_text().splitlines())
    return {k: v for k, _, v in pairs}


def _assert_clean(seen: dict[str, str], root: Path) -> None:
    assert not [k for k in seen if k.startswith(("PIXI_", "CONDA_"))]
    entries = seen["PATH"].split(os.pathsep)
    assert FAKE_BIN not in entries
    assert str(root / ".pixi" / "envs" / "dev" / "bin") in entries
    assert seen["GIT_AUTHOR_NAME"] == "Someone"


def test_git_commit_hook_env_has_no_server_activation_when_server_is_pixi_activated(
    signing_repo, dump
):
    root = _prepare(signing_repo, "pre-commit", dump)
    (root / "g.txt").write_text("x\n")
    signing_repo.index.add(["g.txt"])

    result = git_commit(signing_repo, "msg")

    assert not isinstance(result, ToolFailure), result
    _assert_clean(_seen(dump), root)


def test_git_push_hook_env_has_no_server_activation_when_server_is_pixi_activated(
    real_repo, tmp_path, dump
):
    root = _prepare(real_repo, "pre-push", dump)
    real_repo.git.checkout("-b", "feat-x")
    bare = Repo.init(tmp_path / "remote.git", bare=True)
    real_repo.create_remote("origin", bare.git_dir)

    result = git_push(real_repo, "origin", "feat-x", set_upstream=True)

    assert not isinstance(result, ToolFailure), result
    _assert_clean(_seen(dump), root)


def test_git_merge_hook_env_has_no_server_activation_when_server_is_pixi_activated(
    real_repo, signing_not_enforced, dump
):
    root = _prepare(real_repo, "pre-merge-commit", dump)
    real_repo.git.checkout("-b", "feat")
    (root / "g.txt").write_text("feat\n")
    real_repo.index.add(["g.txt"])
    real_repo.index.commit("feat change")
    real_repo.git.checkout("main")
    (root / "h.txt").write_text("main\n")
    real_repo.index.add(["h.txt"])
    real_repo.index.commit("main change")

    result = git_merge(real_repo, "feat", no_ff=True)

    assert not isinstance(result, ToolFailure), result
    _assert_clean(_seen(dump), root)


def test_git_rebase_hook_env_has_no_server_activation_when_server_is_pixi_activated(
    real_repo, signing_not_enforced, dump
):
    root = _prepare(real_repo, "pre-rebase", dump)
    real_repo.git.checkout("-b", "feat")
    (root / "g.txt").write_text("feat\n")
    real_repo.index.add(["g.txt"])
    real_repo.index.commit("feat change")
    real_repo.git.checkout("main")
    (root / "h.txt").write_text("main\n")
    real_repo.index.add(["h.txt"])
    real_repo.index.commit("main change")
    real_repo.git.checkout("feat")

    result = git_rebase(real_repo, "main")

    assert "rror" not in str(result)[:80], result
    _assert_clean(_seen(dump), root)


def test_strip_server_activation_keeps_system_path_when_conda_prefix_is_usr(
    monkeypatch,
):
    monkeypatch.setenv("CONDA_PREFIX", "/usr")
    monkeypatch.setattr(hook_env, "_SERVER_ENV_ROOTS", ())
    path = os.pathsep.join(["/usr/bin", "/usr/local/bin"])

    assert strip_server_activation({"PATH": path}) == {"PATH": path}


def test_strip_server_activation_drops_stacked_conda_parent_prefixes(
    monkeypatch, tmp_path
):
    parent = tmp_path / "base"
    monkeypatch.setenv("CONDA_PREFIX_1", str(parent))
    path = os.pathsep.join([str(parent / "bin"), "/usr/bin"])

    assert strip_server_activation({"PATH": path}) == {"PATH": "/usr/bin"}


def test_strip_server_activation_drops_roots_set_after_import_when_dotenv_loaded(
    monkeypatch, tmp_path
):
    late = tmp_path / "late-env"
    monkeypatch.setenv("CONDA_PREFIX", str(late))
    path = os.pathsep.join([str(late / "bin"), "/usr/bin"])

    assert strip_server_activation({"PATH": path}) == {"PATH": "/usr/bin"}


def test_strip_server_activation_drops_symlinked_alias_of_server_env(
    monkeypatch, tmp_path
):
    real = tmp_path / "env"
    (real / "bin").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(hook_env, "_SERVER_ENV_ROOTS", (real,))
    path = os.pathsep.join([str(alias / "bin"), "/usr/bin"])

    assert strip_server_activation({"PATH": path}) == {"PATH": "/usr/bin"}


def test_strip_server_activation_drops_activation_vars_and_server_path_entries():
    env = {
        "PIXI_X": "1",
        "CONDA_Y": "2",
        "KEEP": "3",
        "PATH": os.pathsep.join(
            [FAKE_BIN, "/usr/bin", "/srv/fake/.pixi/envs/defaultx"]
        ),
    }

    stripped = strip_server_activation(env)

    assert stripped == {
        "KEEP": "3",
        "PATH": os.pathsep.join(["/usr/bin", "/srv/fake/.pixi/envs/defaultx"]),
    }
    assert "PIXI_X" in env  # input untouched


def test_strip_server_activation_keeps_env_unchanged_when_no_path_key():
    assert strip_server_activation({"A": "1"}) == {"A": "1"}


def test_hook_path_env_readds_server_env_bin_when_it_equals_a_repo_prefix():
    result = hook_path_env([FAKE_BIN], f"{FAKE_BIN}{os.pathsep}/usr/bin")

    assert result == {"PATH": f"{FAKE_BIN}{os.pathsep}/usr/bin"}


def test_hook_path_env_drops_server_env_bin_when_prefixes_differ(monkeypatch):
    result = hook_path_env(["/repo/bin"])

    assert FAKE_BIN not in result["PATH"].split(os.pathsep)
    assert result["PATH"].startswith("/repo/bin")


def test_git_executable_resolves_when_child_path_has_server_env_stripped():
    stripped = strip_server_activation(os.environ)

    assert FAKE_BIN not in stripped["PATH"].split(os.pathsep)
    assert os.path.isabs(git_executable())
