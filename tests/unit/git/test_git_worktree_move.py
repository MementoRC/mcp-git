"""git_worktree_move and the 'not a working tree' hint against real repos (#387)."""

from pathlib import Path

import pytest

from mcp_server_git.git.operations_extended import (
    git_worktree_list,
    git_worktree_move,
    git_worktree_remove,
)
from mcp_server_git.utils.git_import import Repo

_HINT = "repo_path must be a worktree of the same repository as worktree_path"


def _init(path: Path) -> Repo:
    path.mkdir()
    repo = Repo.init(path, initial_branch="main")
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
        cw.set_value("commit", "gpgsign", "false")
    (path / "a.txt").write_text("a\n")
    (path / ".gitignore").write_text("*.log\n")
    repo.git.add("a.txt", ".gitignore")
    repo.git.commit("-m", "commit 0")
    return repo


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return _init(tmp_path / "main_repo")


@pytest.fixture
def linked(repo: Repo, tmp_path: Path) -> Path:
    wt = tmp_path / "old" / "wt"
    wt.parent.mkdir()
    repo.git.worktree("add", "-b", "feat", str(wt))
    return wt


def test_git_worktree_move_relocates_worktree_when_new_parent_differs(
    repo: Repo, linked: Path, tmp_path: Path
):
    (linked / "untracked.txt").write_text("u\n")
    (linked / "build.log").write_text("ignored\n")
    new = tmp_path / "elsewhere" / "moved"
    new.parent.mkdir()

    result = git_worktree_move(repo, str(linked), str(new))

    assert "✅" in result
    assert new.is_dir()
    assert not linked.exists()
    assert str(new.resolve()) in git_worktree_list(repo)
    assert str(linked.resolve()) not in git_worktree_list(repo)
    assert (new / "untracked.txt").read_text() == "u\n"
    assert (new / "build.log").read_text() == "ignored\n"
    assert Repo(new).active_branch.name == "feat"


def test_git_worktree_move_relocates_worktree_when_head_detached(
    repo: Repo, tmp_path: Path
):
    wt = tmp_path / "detached"
    repo.git.worktree("add", "--detach", str(wt))
    new = tmp_path / "detached_moved"

    result = git_worktree_move(repo, str(wt), str(new))

    assert "✅" in result
    assert new.is_dir()
    assert Repo(new).head.is_detached
    assert "detached" in git_worktree_list(repo)
    registered = [
        line.removeprefix("worktree ")
        for line in repo.git.worktree("list", "--porcelain").splitlines()
        if line.startswith("worktree ")
    ]
    assert str(new.resolve()) in registered
    assert str(wt.resolve()) not in registered


def test_git_worktree_move_reports_nested_path_when_new_path_is_existing_dir(
    repo: Repo, linked: Path, tmp_path: Path
):
    target = tmp_path / "container"
    target.mkdir()

    result = git_worktree_move(repo, str(linked), str(target))

    final = target / linked.name
    assert "✅" in result
    assert final.is_dir()
    assert f"→ {final}" in result
    assert f"worktree {final.resolve()}" in repo.git.worktree("list", "--porcelain")


def test_git_worktree_move_fails_when_worktree_locked_and_force_false(
    repo: Repo, linked: Path, tmp_path: Path
):
    repo.git.worktree("lock", str(linked))
    new = tmp_path / "moved"

    result = git_worktree_move(repo, str(linked), str(new))

    assert "❌" in str(result)
    assert "locked" in str(result)
    assert linked.is_dir()
    assert not new.exists()


def test_git_worktree_move_moves_locked_worktree_when_force_true(
    repo: Repo, linked: Path, tmp_path: Path
):
    repo.git.worktree("lock", str(linked))
    new = tmp_path / "moved"

    result = git_worktree_move(repo, str(linked), str(new), force=True)

    assert "✅" in result
    assert new.is_dir()
    assert not linked.exists()


def test_git_worktree_move_fails_when_target_is_existing_file(
    repo: Repo, linked: Path, tmp_path: Path
):
    target = tmp_path / "occupied"
    target.write_text("x\n")

    result = git_worktree_move(repo, str(linked), str(target))

    assert "❌" in str(result)
    assert linked.is_dir()
    assert target.read_text() == "x\n"


def test_git_worktree_move_fails_when_target_dir_already_holds_same_name(
    repo: Repo, linked: Path, tmp_path: Path
):
    """git moves INTO an existing directory, so a non-empty clash inside it must fail."""
    target = tmp_path / "occupied"
    clash = target / linked.name
    clash.mkdir(parents=True)
    (clash / "file.txt").write_text("x\n")

    result = git_worktree_move(repo, str(linked), str(target))

    assert "❌" in str(result)
    assert linked.is_dir()
    assert (clash / "file.txt").exists()


def test_git_worktree_move_adds_hint_when_repo_path_is_unrelated_repo(
    repo: Repo, linked: Path, tmp_path: Path
):
    other = _init(tmp_path / "other_repo")

    result = git_worktree_move(other, str(linked), str(tmp_path / "moved"))

    assert "is not a working tree" in str(result)
    assert _HINT in str(result)
    assert linked.is_dir()


def test_git_worktree_remove_adds_hint_when_repo_path_is_unrelated_repo(
    repo: Repo, linked: Path, tmp_path: Path
):
    other = _init(tmp_path / "other_repo")

    result = git_worktree_remove(other, str(linked))

    assert "is not a working tree" in str(result)
    assert _HINT in str(result)
    assert linked.is_dir()


def test_git_worktree_move_omits_hint_when_path_contains_phrase_and_worktree_locked(
    repo: Repo, tmp_path: Path
):
    wt = tmp_path / "is not a working tree"
    repo.git.worktree("add", "-b", "odd", str(wt))
    repo.git.worktree("lock", str(wt))

    result = git_worktree_move(repo, str(wt), str(tmp_path / "moved"))

    assert "❌" in str(result)
    assert _HINT not in str(result)


def test_git_worktree_move_omits_hint_when_failure_unrelated_to_repo(
    repo: Repo, linked: Path, tmp_path: Path
):
    repo.git.worktree("lock", str(linked))

    result = git_worktree_move(repo, str(linked), str(tmp_path / "moved"))

    assert "locked" in str(result)
    assert _HINT not in str(result)
