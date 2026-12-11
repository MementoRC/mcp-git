"""Post-rebase content check with rollback (Sourcery threads 10 and 12 on #377).

A replay's result cannot be predicted from the commits it replays, so the
rebase result is compared with the old tip and rolled back when it touches a
protected path no reviewed tip explains. Real git throughout; the only fake is
``_github_url`` (a local bare repo).
"""

import pytest
from git import Repo

from mcp_server_git.git import _reviewed_refs
from mcp_server_git.git._rebase_ops import git_continue, git_rebase
from mcp_server_git.git._rebase_postcheck import pick_guarded
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import (
    commit_all,
    install_github,
    make_repo,
    protect,
    publish,
    write_policy,
)
from tests.test_agent_gate_history_ops import (
    LOCKED,
    _assert_ok,
    _assert_refused,
    _commit,
    _file,
    _git_path,
    _head,
    _write,
)

BODY = "one\ntwo\nthree\nfour\nfive\nsix\n"


@pytest.fixture(autouse=True)
def _fresh_cache():
    _reviewed_refs.reset_cache()
    yield
    _reviewed_refs.reset_cache()


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    return make_repo(tmp_path / "work")


def _reviewed_rename_upstream(repo: Repo, also_edit: str | None = None) -> None:
    """Branch ``up`` (published) renames b.txt into the locked dir; HEAD stays on feature."""
    _commit(repo, "b.txt", BODY)
    repo.git.checkout("-b", "up")
    repo.git.mv("b.txt", "docs/locked/b.txt")
    if also_edit:
        _write(repo, also_edit, "up\n")
    commit_all(repo, "move b under locked")
    publish(repo, repo.head.commit.hexsha)
    repo.git.checkout("feature")


def test_git_rebase_refuses_and_rolls_back_when_replayed_edit_follows_reviewed_rename(
    repo,
):
    _reviewed_rename_upstream(repo)
    _commit(repo, "b.txt", BODY + "evil\n")
    before = _head(repo)

    result = git_rebase(repo, "up")

    _assert_refused(result)
    assert "rolled back" in result
    assert "docs/locked/b.txt" in result
    assert _head(repo) == before
    assert repo.active_branch.name == "feature"
    assert not _file(repo, "docs/locked/b.txt").exists()
    assert _file(repo, "b.txt").read_text() == BODY + "evil\n"
    assert not repo.is_dirty()


def test_git_rebase_allows_reviewed_rename_when_branch_does_not_edit_the_renamed_file(
    repo,
):
    _reviewed_rename_upstream(repo)
    _commit(repo, "mine.txt")

    _assert_ok(git_rebase(repo, "up"))

    assert _file(repo, "docs/locked/b.txt").read_text() == BODY
    assert _file(repo, "mine.txt").exists()


def test_git_rebase_refuses_and_rolls_back_when_onto_drops_reviewed_protected_file(
    repo,
):
    before_x = _commit(repo, "plain.txt", "older\n")
    added = _commit(repo, LOCKED)
    publish(repo, added)
    _commit(repo, "later.txt")
    before = _head(repo)

    result = git_rebase(repo, "feature", onto=before_x, fork_point=added)

    _assert_refused(result)
    assert "rolled back" in result
    assert LOCKED in result
    assert _head(repo) == before
    assert _file(repo, LOCKED).exists()


def test_git_rebase_allows_onto_when_no_protected_path_differs(repo):
    older = _commit(repo, "plain.txt", "older\n")
    fork = _commit(repo, "plain.txt", "newer\n")
    _commit(repo, "later.txt")

    _assert_ok(git_rebase(repo, "feature", onto=older, fork_point=fork))

    assert _file(repo, "docs/locked/keep.txt").exists()


def test_git_rebase_warns_and_keeps_result_when_replayed_edit_follows_rename_in_flag_mode(
    repo,
):
    protect("flag")
    _reviewed_rename_upstream(repo)
    _commit(repo, "b.txt", BODY + "evil\n")
    before = _head(repo)

    result = git_rebase(repo, "up")

    _assert_ok(result)
    assert "Flagged: the rebase result touched" in result
    assert _head(repo) != before
    assert _file(repo, "docs/locked/b.txt").exists()


def _stopped_rebase_with_carry(repo: Repo) -> str:
    """Rebase onto the reviewed rename stops on a plain.txt conflict; returns the old tip.

    The commit still to replay edits b.txt, which the rename moved under locked/.
    """
    _reviewed_rename_upstream(repo, also_edit="plain.txt")
    _commit(repo, "plain.txt", "mine\n")
    _commit(repo, "b.txt", BODY + "evil\n")
    before = _head(repo)
    stopped = git_rebase(repo, "up")
    assert isinstance(stopped, ToolFailure)
    assert not stopped.startswith(PROTECTED_PATH_REFUSED)
    assert _git_path(repo, "rebase-merge").is_dir()
    return before


def test_git_continue_refuses_and_rolls_back_when_finished_rebase_carries_edit_into_protected_path(
    repo,
):
    before = _stopped_rebase_with_carry(repo)
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")

    result = git_continue(repo, "rebase")

    _assert_refused(result)
    assert "rolled back" in result
    assert _head(repo) == before
    assert repo.active_branch.name == "feature"
    assert not _git_path(repo, "rebase-merge").exists()
    assert not _file(repo, "docs/locked/b.txt").exists()


def test_git_continue_succeeds_when_finished_rebase_touches_no_unreviewed_protected_path(
    repo,
):
    _reviewed_rename_upstream(repo, also_edit="plain.txt")
    _commit(repo, "plain.txt", "mine\n")
    _commit(repo, "mine.txt")
    assert isinstance(git_rebase(repo, "up"), ToolFailure)
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")

    _assert_ok(git_continue(repo, "rebase"))

    assert _file(repo, "docs/locked/b.txt").read_text() == BODY


def test_git_continue_refuses_before_continuing_when_orig_head_is_unreadable(repo):
    _stopped_rebase_with_carry(repo)
    (_git_path(repo, "rebase-merge") / "orig-head").unlink()
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")

    result = git_continue(repo, "rebase")

    _assert_refused(result)
    assert "fail closed" in result
    assert _git_path(repo, "rebase-merge").is_dir()


def test_git_continue_refuses_before_continuing_when_orig_head_is_not_a_commit_id(repo):
    _stopped_rebase_with_carry(repo)
    (_git_path(repo, "rebase-merge") / "orig-head").write_text("not-a-sha\n")
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")

    _assert_refused(git_continue(repo, "rebase"))

    assert _git_path(repo, "rebase-merge").is_dir()


def test_git_continue_succeeds_when_no_rules_exist_and_rebase_carries_edit_into_locked_dir(
    repo,
):
    write_policy("version = 1\n")
    before = _stopped_rebase_with_carry(repo)
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")

    _assert_ok(git_continue(repo, "rebase"))

    assert _head(repo) != before
    assert _file(repo, "docs/locked/b.txt").exists()


def test_pick_guarded_refuses_and_rolls_back_when_commit_creates_protected_content(
    repo,
):
    before = _head(repo)

    def commit_locked() -> str:
        _commit(repo, LOCKED)
        return "picked"

    result = pick_guarded(repo, commit_locked)

    _assert_refused(result)
    assert "rolled back" in result
    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_pick_guarded_returns_result_when_commit_touches_only_unprotected_paths(repo):
    def commit_plain() -> str:
        _commit(repo, "plain.txt", "changed\n")
        return "picked"

    assert pick_guarded(repo, commit_plain) == "picked"
