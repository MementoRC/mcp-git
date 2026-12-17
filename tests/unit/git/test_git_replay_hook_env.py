"""git_merge, git_rebase, git_cherry_pick and --continue find hook tools in the
repo's pixi envs (#389), as git_push and git_commit already do (#388)."""

import shutil
from pathlib import Path

import pytest

from mcp_server_git.git._continue_ops import git_continue
from mcp_server_git.git._git_env import git_env
from mcp_server_git.git._rebase_ops import git_cherry_pick, git_merge, git_rebase
from mcp_server_git.git._remote_ops import git_pull
from mcp_server_git.git.hook_env import HOOK_PATH_ENV, HOOK_PIXI_ENV
from mcp_server_git.utils.git_import import Repo
from mcp_server_git.utils.tool_failure import ToolFailure

TOOL = "fake-replay-tool"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(HOOK_PATH_ENV, raising=False)
    monkeypatch.delenv(HOOK_PIXI_ENV, raising=False)


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "marker"


@pytest.fixture
def hooked_repo(real_repo: Repo, marker: Path, signing_not_enforced) -> Repo:
    """real_repo whose only copy of ``TOOL`` is in .pixi/envs/dev/bin; the tool
    appends the name of the hook that called it to *marker*."""
    root = Path(real_repo.working_dir)
    (root / "pixi.toml").write_text("")
    (root / ".gitignore").write_text(".pixi/\n")
    (root / "f.txt").write_text("base\n")
    real_repo.index.add([".gitignore", "pixi.toml", "f.txt"])
    real_repo.index.commit("base")
    tool_dir = root / ".pixi" / "envs" / "dev" / "bin"
    tool_dir.mkdir(parents=True)
    tool = tool_dir / TOOL
    tool.write_text(f'#!/bin/sh\necho "$1" >> "{marker}"\nexit 0\n')
    tool.chmod(0o755)
    return real_repo


def _install_hooks(repo: Repo, *names: str) -> None:
    for name in names:
        hook = Path(repo.git_dir) / "hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\n{TOOL} "$(basename "$0")"\n')
        hook.chmod(0o755)


def _commit_file(repo: Repo, name: str, text: str, message: str) -> str:
    (Path(repo.working_dir) / name).write_text(text)
    repo.index.add([name])
    return repo.index.commit(message).hexsha


def _diverge(repo: Repo, filename: str = "g.txt", same: bool = False) -> str:
    """main and feat each get one commit; returns feat's SHA. main is checked out.

    With *same* both edit f.txt, so replaying feat onto main conflicts."""
    repo.git.checkout("-b", "feat")
    target = "f.txt" if same else filename
    feat_sha = _commit_file(repo, target, "feat\n", "feat change")
    repo.git.checkout("main")
    _commit_file(repo, target if same else "h.txt", "main\n", "main change")
    return feat_sha


def _resolve(repo: Repo) -> None:
    (Path(repo.working_dir) / "f.txt").write_text("resolved\n")
    repo.git.add("f.txt")


def _fired(marker: Path) -> set[str]:
    return set(marker.read_text().split()) if marker.exists() else set()


def test_git_merge_runs_pre_merge_commit_hook_with_pixi_tool_when_tool_only_in_env(
    hooked_repo, marker
):
    _diverge(hooked_repo)
    _install_hooks(hooked_repo, "pre-merge-commit")

    result = git_merge(hooked_repo, "feat", no_ff=True)

    assert not isinstance(result, ToolFailure), result
    assert _fired(marker) == {"pre-merge-commit"}


def test_git_merge_reports_hook_env_missing_tool_when_env_dir_removed(hooked_repo):
    _diverge(hooked_repo)
    _install_hooks(hooked_repo, "pre-merge-commit")
    shutil.rmtree(Path(hooked_repo.working_dir) / ".pixi")

    result = git_merge(hooked_repo, "feat", no_ff=True)

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result
    assert "PATH prefixes tried" in result


def test_git_rebase_runs_pre_rebase_hook_with_pixi_tool_when_tool_only_in_env(
    hooked_repo, marker
):
    _diverge(hooked_repo)
    hooked_repo.git.checkout("feat")
    _install_hooks(hooked_repo, "pre-rebase")

    result = git_rebase(hooked_repo, "main")

    assert not isinstance(result, ToolFailure), result
    assert "pre-rebase" in _fired(marker)


def test_git_rebase_reports_hook_env_missing_tool_when_env_dir_removed(hooked_repo):
    _diverge(hooked_repo)
    hooked_repo.git.checkout("feat")
    _install_hooks(hooked_repo, "pre-rebase")
    shutil.rmtree(Path(hooked_repo.working_dir) / ".pixi")

    result = git_rebase(hooked_repo, "main")

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result


def test_git_cherry_pick_runs_post_commit_hook_with_pixi_tool_when_tool_only_in_env(
    hooked_repo, marker
):
    feat_sha = _diverge(hooked_repo)
    _install_hooks(hooked_repo, "prepare-commit-msg", "post-commit")

    result = git_cherry_pick(hooked_repo, feat_sha)

    assert not isinstance(result, ToolFailure), result
    assert _fired(marker) == {"post-commit", "prepare-commit-msg"}


def test_git_cherry_pick_reports_hook_env_missing_tool_when_env_dir_removed(
    hooked_repo,
):
    feat_sha = _diverge(hooked_repo)
    _install_hooks(hooked_repo, "prepare-commit-msg")
    shutil.rmtree(Path(hooked_repo.working_dir) / ".pixi")

    result = git_cherry_pick(hooked_repo, feat_sha)

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result


def _start_conflict(repo: Repo, operation: str) -> None:
    """Leave *operation* stopped on a conflict in f.txt, then resolve it."""
    feat_sha = _diverge(repo, same=True)
    if operation == "rebase":
        repo.git.checkout("feat")
    started = {
        "cherry-pick": lambda: git_cherry_pick(repo, feat_sha),
        "rebase": lambda: git_rebase(repo, "main"),
        "merge": lambda: git_merge(repo, "feat", no_ff=True),
    }[operation]()
    assert isinstance(started, ToolFailure), started
    _resolve(repo)


@pytest.mark.parametrize("operation", ["cherry-pick", "rebase", "merge"])
def test_git_continue_runs_commit_hooks_with_pixi_tool_when_conflict_resolved(
    hooked_repo, marker, operation
):
    _start_conflict(hooked_repo, operation)
    _install_hooks(hooked_repo, "prepare-commit-msg", "post-commit")

    result = git_continue(hooked_repo, operation)

    assert not isinstance(result, ToolFailure), result
    assert _fired(marker) == {"prepare-commit-msg", "post-commit"}


@pytest.mark.parametrize("operation", ["cherry-pick", "rebase", "merge"])
def test_git_continue_reports_hook_env_missing_tool_when_env_dir_removed(
    hooked_repo, operation
):
    _start_conflict(hooked_repo, operation)
    _install_hooks(hooked_repo, "prepare-commit-msg")
    shutil.rmtree(Path(hooked_repo.working_dir) / ".pixi")

    result = git_continue(hooked_repo, operation)

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result


def test_git_pull_reports_hook_env_missing_tool_when_env_dir_removed(
    hooked_repo, tmp_path
):
    upstream = hooked_repo.clone(tmp_path / "upstream")
    _commit_file(upstream, "u.txt", "up\n", "upstream change")
    hooked_repo.create_remote("origin", upstream.working_dir)
    hooked_repo.git.fetch("origin")
    hooked_repo.git.config("pull.rebase", "false")
    _commit_file(hooked_repo, "local.txt", "local\n", "local change")
    _install_hooks(hooked_repo, "pre-merge-commit")
    shutil.rmtree(Path(hooked_repo.working_dir) / ".pixi")

    result = git_pull(hooked_repo, "origin", "main")

    assert isinstance(result, ToolFailure)
    assert "HOOK_ENV_MISSING_TOOL" in result


@pytest.mark.parametrize("sub", ["merge", "rebase", "cherry-pick", "pull", "push"])
def test_git_env_prefixes_path_and_keeps_other_env_when_subcommand_runs_hooks(
    hooked_repo, sub
):
    root = hooked_repo.working_dir
    base = {"PATH": "/usr/bin", "KEEP_ME": "1", "GIT_AUTHOR_NAME": "Someone"}

    env = git_env(["git", sub, "x"], base, cwd=root)

    assert env["PATH"].startswith(str(Path(root) / ".pixi" / "envs" / "dev" / "bin"))
    assert env["PATH"].endswith("/usr/bin")
    assert (env["KEEP_ME"], env["GIT_AUTHOR_NAME"]) == ("1", "Someone")


def test_git_env_leaves_path_unchanged_when_subcommand_runs_no_hooks(hooked_repo):
    base = {"PATH": "/usr/bin", "KEEP_ME": "1"}

    env = git_env(["git", "status"], base, cwd=hooked_repo.working_dir)

    assert env["PATH"] == "/usr/bin"
    assert env["KEEP_ME"] == "1"
