"""git_stash_pop pins the stash SHA it checked (#375 item 3)."""

from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _stash_ops
from mcp_server_git.git._stash_ops import git_stash_pop
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import make_repo, protect

LOCKED = "docs/locked/keep.txt"


@pytest.fixture
def repo(tmp_path) -> Repo:
    return make_repo(tmp_path / "work")


def _write(repo: Repo, rel: str, text: str) -> None:
    (Path(str(repo.working_tree_dir)) / rel).write_text(text)


def _read(repo: Repo, rel: str) -> str:
    return (Path(str(repo.working_tree_dir)) / rel).read_text()


def _stash_shas(repo: Repo) -> list[str]:
    return repo.git.stash("list", "--format=%H").split()


def test_git_stash_pop_applies_pinned_sha_when_stash_zero_changes_in_between(
    repo, monkeypatch
):
    protect()
    _write(repo, "plain.txt", "first\n")
    repo.git.stash("push")
    (pinned,) = _stash_shas(repo)
    real_paths = _stash_ops._stash_paths

    def push_locked_stash_after_check(repo_arg, sha):
        paths = real_paths(repo_arg, sha)
        _write(repo, LOCKED, "evil\n")
        repo.git.stash("push")  # a different stash is now stash@{0}
        return paths

    monkeypatch.setattr(_stash_ops, "_stash_paths", push_locked_stash_after_check)
    result = git_stash_pop(repo)
    assert not isinstance(result, ToolFailure)
    assert _read(repo, "plain.txt") == "first\n"  # the checked stash landed
    assert _read(repo, LOCKED) == "keep\n"  # the swapped-in stash did not
    assert pinned in _stash_shas(repo)  # nothing was dropped
    assert len(_stash_shas(repo)) == 2
    assert "no stash was dropped" in result


def test_git_stash_pop_drops_stash_when_selector_still_names_pinned_sha(repo):
    _write(repo, "plain.txt", "first\n")
    repo.git.stash("push")
    assert "Successfully popped latest stash" in git_stash_pop(repo)
    assert _stash_shas(repo) == []
    assert _read(repo, "plain.txt") == "first\n"


def test_git_stash_pop_drops_only_selected_stash_when_selector_is_given(repo):
    _write(repo, "plain.txt", "old\n")
    repo.git.stash("push")
    _write(repo, "plain.txt", "new\n")
    repo.git.stash("push")
    newest, oldest = _stash_shas(repo)
    assert "popped stash stash@{1}" in git_stash_pop(repo, "stash@{1}")
    assert _stash_shas(repo) == [newest]
    assert oldest not in _stash_shas(repo)
    assert _read(repo, "plain.txt") == "old\n"


def test_git_stash_pop_refuses_when_pinned_stash_holds_protected_path(repo):
    _write(repo, LOCKED, "edited\n")
    repo.git.stash("push")
    protect()
    result = git_stash_pop(repo, "stash@{0}")
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert len(_stash_shas(repo)) == 1
    assert _read(repo, LOCKED) == "keep\n"


def test_git_stash_pop_fails_when_selector_names_no_stash(repo):
    result = git_stash_pop(repo, "stash@{3}")
    assert isinstance(result, ToolFailure)
    assert "no such stash" in result
