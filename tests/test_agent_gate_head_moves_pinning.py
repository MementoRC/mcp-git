"""Remote-only worktree branches and refs moved between check and checkout (real repos)."""

from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _branch_ops
from mcp_server_git.git._branch_ops import git_checkout
from mcp_server_git.git.operations_extended import git_worktree_add
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import (
    commit_all,
    install_github,
    make_repo,
    protect,
    publish,
)

LOCKED = "docs/locked/new.txt"


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    return make_repo(tmp_path / "work")


def _branch(repo: Repo, name: str, rel: str) -> str:
    """New branch off HEAD with one commit; HEAD returns to its own branch."""
    home = repo.active_branch.name
    repo.git.checkout("-b", name)
    path = Path(str(repo.working_tree_dir)) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{name}\n")
    commit_all(repo, name)
    sha = repo.head.commit.hexsha
    repo.git.checkout(home)
    return sha


def _remote_only(repo: Repo, name: str, rel: str, remote: str = "origin") -> str:
    """A branch that exists only as ``refs/remotes/<remote>/<name>``."""
    sha = _branch(repo, name, rel)
    repo.git.branch("-D", name)
    repo.git.update_ref(f"refs/remotes/{remote}/{name}", sha)
    return sha


def test_git_worktree_add_creates_tracking_branch_when_one_remote_has_it(
    repo, tmp_path
):
    sha = _remote_only(repo, "topic", "other.txt")

    result = git_worktree_add(repo, str(tmp_path / "wt"), branch="topic")

    assert not isinstance(result, ToolFailure), result
    assert repo.commit("topic").hexsha == sha
    assert repo.git.rev_parse("topic@{upstream}") == sha
    assert repo.git.config("branch.topic.remote") == "origin"


def test_git_worktree_add_refuses_remote_only_branch_when_it_touches_protected_path(
    repo, tmp_path
):
    _remote_only(repo, "topic", LOCKED)

    result = git_worktree_add(repo, str(tmp_path / "wt"), branch="topic")

    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert "topic" not in [h.name for h in repo.heads]
    assert not (tmp_path / "wt").exists()


def test_git_worktree_add_succeeds_when_remote_only_branch_is_reviewed(repo, tmp_path):
    publish(repo, _remote_only(repo, "topic", LOCKED))

    result = git_worktree_add(repo, str(tmp_path / "wt"), branch="topic")

    assert not isinstance(result, ToolFailure), result
    assert (tmp_path / "wt" / LOCKED).exists()


def test_git_worktree_add_fails_when_several_remotes_have_the_branch(repo, tmp_path):
    repo.create_remote("upstream", "https://github.com/acme/other.git")
    _remote_only(repo, "topic", "other.txt")
    repo.git.update_ref(
        "refs/remotes/upstream/topic", repo.commit("origin/topic").hexsha
    )

    result = git_worktree_add(repo, str(tmp_path / "wt"), branch="topic")

    assert isinstance(result, ToolFailure)
    assert "topic" not in [h.name for h in repo.heads]
    assert not (tmp_path / "wt").exists()


def test_git_worktree_add_fails_when_no_remote_has_the_branch(repo, tmp_path):
    result = git_worktree_add(repo, str(tmp_path / "wt"), branch="nowhere")

    assert isinstance(result, ToolFailure)
    assert not (tmp_path / "wt").exists()


def _move_side_before_checkout(repo: Repo, monkeypatch, onto: str) -> None:
    """After the check, before the act: point ``side`` at *onto* (the race)."""

    def moved(repo_, ref, action, allow=False):
        repo_.git.branch("-f", "side", onto)

    monkeypatch.setattr(_branch_ops, "ignored_overwrite_failure", moved)


def test_git_checkout_restores_head_and_refuses_when_ref_moves_after_check(
    repo, monkeypatch
):
    _branch(repo, "side", "other.txt")  # harmless when checked
    _branch(repo, "evil", LOCKED)
    _move_side_before_checkout(repo, monkeypatch, "evil")
    before = repo.head.commit.hexsha

    result = git_checkout(repo, "side")

    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert "moved between" in result
    assert repo.active_branch.name == "feature"
    assert repo.head.commit.hexsha == before
    assert not (Path(str(repo.working_tree_dir)) / LOCKED).exists()


def test_git_checkout_succeeds_when_ref_does_not_move_after_check(repo):
    sha = _branch(repo, "side", "other.txt")

    result = git_checkout(repo, "side")

    assert not isinstance(result, ToolFailure), result
    assert repo.head.commit.hexsha == sha
