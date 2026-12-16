"""hook_env: PATH prefixes for git hooks (#388)."""

import os
from pathlib import Path

import pytest

from mcp_server_git.git.hook_env import (
    HOOK_PATH_ENV,
    HOOK_PIXI_ENV,
    hook_env,
    hook_path_prefixes,
    is_missing_tool_failure,
    main_worktree_root,
    missing_tool_output,
)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(HOOK_PATH_ENV, raising=False)
    monkeypatch.delenv(HOOK_PIXI_ENV, raising=False)
    return home


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root


def _env_bin(root: Path, name: str) -> Path:
    path = root / ".pixi" / "envs" / name / "bin"
    path.mkdir(parents=True)
    return path


def test_hook_env_prefixes_path_with_default_env_when_pixi_toml_present(tmp_path):
    root = _repo(tmp_path)
    (root / "pixi.toml").write_text("")
    default = _env_bin(root, "default")

    env = hook_env(root)

    assert env["PATH"].split(os.pathsep)[0] == str(default)


def test_hook_path_prefixes_orders_default_dev_quality_then_rest_when_unconfigured(
    tmp_path,
):
    root = _repo(tmp_path)
    (root / "pixi.toml").write_text("")
    bins = {
        n: _env_bin(root, n) for n in ("zeta", "quality", "dev", "default", "alpha")
    }

    result = hook_path_prefixes(root)

    expected = [bins[n] for n in ("default", "dev", "quality", "alpha", "zeta")]
    assert result == [str(p) for p in expected]


def test_hook_path_prefixes_uses_only_selected_envs_when_pixi_env_set(
    tmp_path, monkeypatch
):
    root = _repo(tmp_path)
    (root / "pixi.toml").write_text("")
    _env_bin(root, "default")
    dev = _env_bin(root, "dev")
    quality = _env_bin(root, "quality")
    monkeypatch.setenv(HOOK_PIXI_ENV, "quality,dev,missing")

    assert hook_path_prefixes(root) == [str(quality), str(dev)]


def test_hook_path_prefixes_detects_pixi_when_pyproject_has_tool_pixi(tmp_path):
    root = _repo(tmp_path)
    (root / "pyproject.toml").write_text("[tool.pixi.project]\nname='x'\n")
    dev = _env_bin(root, "dev")

    assert hook_path_prefixes(root) == [str(dev)]


def test_hook_path_prefixes_includes_venv_bin_when_present(tmp_path):
    root = _repo(tmp_path)
    venv = root / ".venv" / "bin"
    venv.mkdir(parents=True)

    assert hook_path_prefixes(root) == [str(venv)]


def test_hook_path_prefixes_ignores_relative_and_missing_entries_in_hook_path(
    tmp_path, monkeypatch
):
    root = _repo(tmp_path)
    good = tmp_path / "good"
    good.mkdir()
    entries = os.pathsep.join(["relative/dir", str(tmp_path / "gone"), str(good)])
    monkeypatch.setenv(HOOK_PATH_ENV, entries)

    assert hook_path_prefixes(root) == [str(good)]


def test_hook_env_leaves_path_unchanged_when_repo_not_pixi_managed(tmp_path):
    root = _repo(tmp_path)

    assert hook_env(root)["PATH"] == os.environ["PATH"]


def test_hook_env_orders_home_dirs_after_repo_env_and_before_original_path(
    tmp_path, isolated_home, monkeypatch
):
    root = _repo(tmp_path)
    (root / "pixi.toml").write_text("")
    default = _env_bin(root, "default")
    home_pixi = isolated_home / ".pixi" / "bin"
    home_pixi.mkdir(parents=True)
    (home_pixi / "fake-tool").write_text("#!/bin/sh\n")
    # Hermetic and duplicate-bearing, as on CI runners (/snap/bin twice).
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin", "/usr/bin"]))

    parts = hook_env(root)["PATH"].split(os.pathsep)

    assert parts == [str(default), str(home_pixi), "/usr/bin", "/bin"]


def test_hook_path_prefixes_appends_main_env_bins_when_worktree_has_own_env(tmp_path):
    main = _repo(tmp_path)
    (main / "pixi.toml").write_text("")
    main_dev = _env_bin(main, "dev")
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "pixi.toml").write_text("")
    linked_default = _env_bin(linked, "default")

    assert hook_path_prefixes(linked, main) == [str(linked_default), str(main_dev)]


def test_hook_path_prefixes_detects_pixi_when_marker_within_read_limit(tmp_path):
    root = _repo(tmp_path)
    (root / "pyproject.toml").write_text("[tool.pixi.project]\n" + "# pad\n" * 100_000)
    dev = _env_bin(root, "dev")

    assert hook_path_prefixes(root) == [str(dev)]


def test_hook_path_prefixes_ignores_pixi_marker_when_beyond_read_limit(tmp_path):
    root = _repo(tmp_path)
    (root / "pyproject.toml").write_text("# pad\n" * 100_000 + "[tool.pixi.project]\n")
    _env_bin(root, "dev")

    assert hook_path_prefixes(root) == []


def test_main_worktree_root_resolves_relative_gitdir_against_worktree_dir(
    tmp_path, monkeypatch
):
    main = _repo(tmp_path)
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    linked = tmp_path / "wt"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: ../repo/.git/worktrees/wt\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    assert main_worktree_root(linked) == main


def test_hook_path_prefixes_falls_back_to_main_root_when_worktree_has_no_pixi_env(
    tmp_path,
):
    main = _repo(tmp_path)
    (main / "pixi.toml").write_text("")
    dev = _env_bin(main, "dev")
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "pixi.toml").write_text("")

    assert hook_path_prefixes(linked, main) == [str(dev)]


def test_is_missing_tool_failure_distinguishes_missing_tool_from_rejection():
    assert is_missing_tool_failure(
        "`pre-commit` not found. Did you forget to activate your virtualenv?"
    )
    assert is_missing_tool_failure("hooks/pre-commit: 2: x: not found")
    assert is_missing_tool_failure("hooks/pre-push: line 2: x: command not found")
    assert not is_missing_tool_failure("lint says no")
    assert not is_missing_tool_failure("")


@pytest.mark.parametrize(
    "line",
    [
        "/usr/bin/env: 'fake-tool': No such file or directory",
        ".git/hooks/pre-commit: bad interpreter: No such file or directory",
        "error: cannot exec '.git/hooks/pre-commit': No such file or directory",
        "fatal: failed to spawn hook: No such file or directory",
    ],
)
def test_is_missing_tool_failure_returns_true_when_exec_context_names_missing_file(
    line,
):
    assert is_missing_tool_failure(line)


def test_is_missing_tool_failure_returns_false_when_only_a_path_is_missing():
    assert not is_missing_tool_failure("error: f.txt: No such file or directory")


def test_missing_tool_output_includes_matching_stdout_line_when_stderr_lacks_it():
    detail = missing_tool_output("hook failed", "ok\npre-commit: command not found\n")

    assert detail == "hook failed\npre-commit: command not found"


def test_missing_tool_output_returns_stderr_only_when_stdout_has_no_match():
    assert missing_tool_output("boom\n", "fine\n") == "boom"
