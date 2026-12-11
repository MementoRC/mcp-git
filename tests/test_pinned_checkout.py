"""Rollback of a checkout that landed on an unchecked commit (real repos)."""

from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git._pinned_checkout import head_state, verify_checkout
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import commit_all, make_repo


@pytest.fixture
def repo(tmp_path) -> Repo:
    return make_repo(tmp_path / "work")


def _commit(repo: Repo, name: str) -> str:
    (Path(str(repo.working_tree_dir)) / name).write_text(name)
    commit_all(repo, name)
    return repo.head.commit.hexsha


def test_verify_checkout_returns_none_when_head_is_the_checked_sha(repo):
    before = head_state(repo)

    assert verify_checkout(repo, before.sha, before) is None


def test_verify_checkout_restores_branch_when_it_still_sits_on_the_old_sha(repo):
    before = head_state(repo)
    home = repo.active_branch.name
    repo.git.checkout("-b", "other")
    _commit(repo, "other.txt")

    result = verify_checkout(repo, "0" * 40, before)

    assert isinstance(result, ToolFailure)
    assert repo.active_branch.name == home
    assert repo.head.commit.hexsha == before.sha


def test_verify_checkout_restores_old_sha_detached_when_branch_advanced(repo):
    before = head_state(repo)
    home = repo.active_branch.name
    repo.git.checkout("-b", "other")
    advanced = _commit(repo, "advanced.txt")
    repo.git.branch("-f", home, advanced)  # the previous branch moved meanwhile

    result = verify_checkout(repo, "0" * 40, before)

    assert isinstance(result, ToolFailure)
    assert repo.head.is_detached
    assert repo.head.commit.hexsha == before.sha
    assert "advanced meanwhile" in result


def test_verify_checkout_restores_unguarded_when_head_cannot_be_read(repo, monkeypatch):
    before = head_state(repo)
    repo.git.checkout("-b", "other")
    _commit(repo, "other.txt")
    calls: list[int] = []
    real = head_state

    def flaky(r):
        calls.append(1)
        if len(calls) == 1:
            from mcp_server_git.utils.git_import import GitCommandError

            raise GitCommandError(["rev-parse"], 128, b"boom")
        return real(r)

    monkeypatch.setattr("mcp_server_git.git._pinned_checkout.head_state", flaky)

    result = verify_checkout(repo, before.sha, before)

    assert isinstance(result, ToolFailure)
    assert "could not be verified" in result
    assert repo.head.commit.hexsha == before.sha
