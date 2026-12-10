"""Hardening of the history-op protected-path gate (real repos, no mocks)."""

import pytest
from git import Repo

from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._rebase_ops import git_cherry_pick, git_continue, git_rebase
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import (
    commit_all,
    install_github,
    make_repo,
    protect,
    publish,
)
from tests.test_agent_gate_history_ops import (
    LOCKED,
    _assert_ok,
    _assert_refused,
    _branch,
    _commit,
    _conflicting_pick,
    _file,
    _git_path,
    _head,
    _write,
)


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    return make_repo(tmp_path / "work")


def _write_todo(repo: Repo, text: str) -> None:
    todo = _git_path(repo, "sequencer") / "todo"
    todo.parent.mkdir(exist_ok=True)
    todo.write_text(text)


def _stopped_pick_with_todo(repo: Repo, todo_text: str) -> str:
    """Conflicted pick, resolved and staged, with *todo_text* queued; returns HEAD."""
    _conflicting_pick(repo)
    _write_todo(repo, todo_text)
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")
    return _head(repo)


def test_git_rebase_refuses_when_protected_file_added_then_removed_in_range(repo):
    _branch(repo, "up", "other.txt")
    _commit(repo, LOCKED)
    _file(repo, LOCKED).unlink()
    commit_all(repo, "remove it again")
    before = _head(repo)

    _assert_refused(git_rebase(repo, "up"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_rebase_refuses_when_branch_given_and_branch_touches_protected_path(repo):
    (topic,) = _branch(repo, "topic", LOCKED)
    _branch(repo, "up", "other.txt")
    before = _head(repo)

    result = git_rebase(repo, "up", branch="topic")

    _assert_refused(result)
    assert _head(repo) == before
    assert repo.commit("topic").hexsha == topic


def test_git_continue_refuses_rebase_when_rebase_apply_dir_exists(repo):
    _git_path(repo, "rebase-apply").mkdir()
    before = _head(repo)

    _assert_refused(git_continue(repo, "rebase"))

    assert _head(repo) == before


def test_git_continue_refuses_cherry_pick_when_revert_todo_touches_protected_path(
    repo,
):
    (locked_sha,) = _branch(repo, "locked", LOCKED)
    before = _stopped_pick_with_todo(repo, f"revert {locked_sha} later\n")

    _assert_refused(git_continue(repo, "cherry-pick"))

    assert _head(repo) == before
    assert _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_continue_refuses_cherry_pick_when_todo_has_exec_command(repo):
    before = _stopped_pick_with_todo(repo, "exec true\n")

    _assert_refused(git_continue(repo, "cherry-pick"))

    assert _head(repo) == before
    assert _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_continue_refuses_merge_when_staged_index_touches_protected_path(repo):
    _branch(repo, "side", "other.txt")
    _assert_ok(git_merge(repo, "side", no_commit=True))
    _write(repo, LOCKED)
    repo.git.add(LOCKED)
    before = _head(repo)

    _assert_refused(git_continue(repo, "merge"))

    assert _head(repo) == before
    assert _git_path(repo, "MERGE_HEAD").exists()


def test_git_cherry_pick_refuses_merge_commit_when_mainline_diff_touches_protected(
    repo,
):
    base = _head(repo)
    _branch(repo, "side", LOCKED)
    _commit(repo, "mine.txt")
    repo.git.merge("--no-ff", "-m", "merge side", "side")  # ungated, test setup
    merge_sha = _head(repo)
    repo.git.checkout("-b", "other", base)

    result = git_cherry_pick(repo, merge_sha, mainline=1)

    _assert_refused(result)
    assert _head(repo) == base
    assert not _file(repo, LOCKED).exists()
    assert not _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_merge_refuses_when_incoming_deletes_protected_file(repo):
    home = repo.active_branch.name
    repo.git.checkout("-b", "side")
    repo.git.rm("docs/locked/keep.txt")
    commit_all(repo, "delete locked file")
    repo.git.checkout(home)
    before = _head(repo)

    result = git_merge(repo, "side")

    _assert_refused(result)
    assert _head(repo) == before
    assert _file(repo, "docs/locked/keep.txt").exists()


def _review(repo: Repo, sha: str, ref: str = "refs/remotes/origin/development") -> None:
    if ref == "refs/remotes/origin/development":
        publish(repo, sha)
    else:  # a foreign remote's ref is just a local ref: GitHub never saw it
        repo.git.update_ref(ref, sha)


def test_git_rebase_refuses_onto_unreviewed_ref_when_fork_point_is_head(repo):
    _branch(repo, "up", LOCKED)
    before = _head(repo)

    result = git_rebase(repo, "up", onto="up", fork_point=before)

    _assert_refused(result)
    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_rebase_refuses_when_target_is_unreviewed_descendant_of_head(repo):
    _branch(repo, "up", "other.txt", LOCKED)
    before = _head(repo)

    _assert_refused(git_rebase(repo, "up"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_rebase_allows_onto_origin_development_when_change_is_reviewed(repo):
    (locked,) = _branch(repo, "up", LOCKED)
    _review(repo, locked)

    _assert_ok(git_rebase(repo, "origin/development"))

    assert _head(repo) == locked
    assert _file(repo, LOCKED).exists()


def test_git_merge_allows_origin_development_when_protected_change_is_reviewed(repo):
    (locked,) = _branch(repo, "side", LOCKED)
    _review(repo, locked)
    _commit(repo, "mine.txt")

    _assert_ok(git_merge(repo, "origin/development"))

    assert _file(repo, LOCKED).exists()


def test_git_merge_allows_ff_only_when_protected_change_is_reviewed(repo):
    (locked,) = _branch(repo, "side", LOCKED)
    _review(repo, locked)

    _assert_ok(git_merge(repo, "origin/development", ff_only=True))

    assert _head(repo) == locked


def test_git_merge_refuses_when_protected_change_is_only_on_foreign_remote(repo):
    (locked,) = _branch(repo, "side", LOCKED)
    repo.git.remote("add", "other", "https://github.com/Someone/else")
    _review(repo, locked, "refs/remotes/other/main")
    before = _head(repo)

    _assert_refused(git_merge(repo, "other/main"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def _two_branch_merge(repo: Repo, protected_from: str | None) -> str:
    """Branch ``a`` ends in a merge of ``a`` and ``b``; returns the b tip sha.

    ``protected_from`` is None for a clean merge, ``"merge"`` when the merge
    commit itself adds LOCKED (an evil merge), ``"b"`` when branch b carries it.
    """
    home = repo.active_branch.name
    (b_sha,) = _branch(repo, "b", LOCKED if protected_from == "b" else "b.txt")
    _branch(repo, "a", "a.txt")
    repo.git.checkout("a")
    repo.git.merge("--no-ff", "--no-commit", "b")
    if protected_from == "merge":
        _write(repo, LOCKED)
        repo.git.add(LOCKED)
    repo.git.commit("-m", "merge b", "--no-gpg-sign")
    repo.git.checkout(home)
    return b_sha


def test_git_merge_refuses_when_incoming_merge_commit_adds_protected_file(repo):
    _two_branch_merge(repo, "merge")
    before = _head(repo)

    _assert_refused(git_merge(repo, "a"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_merge_allows_clean_merge_commit_when_its_protected_parent_is_reviewed(
    repo,
):
    b_sha = _two_branch_merge(repo, "b")
    _review(repo, b_sha)

    _assert_ok(git_merge(repo, "a"))

    assert _file(repo, LOCKED).exists()


def test_git_merge_refuses_clean_merge_commit_when_its_protected_parent_is_unreviewed(
    repo,
):
    _two_branch_merge(repo, "b")
    before = _head(repo)

    _assert_refused(git_merge(repo, "a"))

    assert _head(repo) == before


def test_git_cherry_pick_rejects_spec_when_it_starts_with_dash(repo):
    before = _head(repo)

    result = git_cherry_pick(repo, "--no-commit")

    assert isinstance(result, ToolFailure)
    assert _head(repo) == before
    assert not _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_merge_names_source_branch_in_message_when_no_message_given(repo):
    _branch(repo, "side", "other.txt")
    _commit(repo, "mine.txt")

    _assert_ok(git_merge(repo, "side"))

    assert len(repo.head.commit.parents) == 2
    assert "'side'" in str(repo.head.commit.message)
