"""Protected-path checks on merge, rebase, cherry-pick and continue (real repos)."""

from pathlib import Path

import pytest
from git import GitCommandError, Repo

from mcp_server_git.git._incoming_paths import sequencer_todo_paths
from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._rebase_ops import (
    git_cherry_pick,
    git_continue,
    git_rebase,
)
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import (
    commit_all,
    install_github,
    make_repo,
    needs_pick_git,
    protect,
    publish,
    write_policy,
)

LOCKED = "docs/locked/new.txt"


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    return make_repo(tmp_path / "work")


def _file(repo: Repo, rel: str) -> Path:
    return Path(str(repo.working_tree_dir)) / rel


def _write(repo: Repo, rel: str, text: str = "x\n") -> None:
    _file(repo, rel).parent.mkdir(parents=True, exist_ok=True)
    _file(repo, rel).write_text(text)


def _commit(repo: Repo, rel: str, text: str = "x\n") -> str:
    _write(repo, rel, text)
    commit_all(repo, f"change {rel}")
    return repo.head.commit.hexsha


def _branch(repo: Repo, name: str, *files: str) -> list[str]:
    """New branch off HEAD with one commit per file; returns the shas, stays on HEAD's branch."""
    home = repo.active_branch.name
    repo.git.checkout("-b", name)
    shas = [_commit(repo, rel, f"{name}\n") for rel in files]
    repo.git.checkout(home)
    return shas


def _head(repo: Repo) -> str:
    return repo.head.commit.hexsha


def _assert_refused(result) -> None:
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)


def _assert_ok(result) -> None:
    assert not isinstance(result, ToolFailure)
    assert result.startswith("✅")


def _git_path(repo: Repo, name: str) -> Path:
    return Path(str(repo.working_tree_dir)) / ".git" / name


def test_git_merge_refuses_when_incoming_touches_protected_path_in_deny_mode(repo):
    _branch(repo, "side", LOCKED)
    before = _head(repo)

    result = git_merge(repo, "side")

    _assert_refused(result)
    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_merge_refuses_ff_only_when_incoming_touches_protected_path(repo):
    _branch(repo, "side", LOCKED)
    before = _head(repo)

    result = git_merge(repo, "side", ff_only=True)

    _assert_refused(result)
    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_merge_refuses_no_commit_when_incoming_touches_protected_path(repo):
    _branch(repo, "side", LOCKED)

    result = git_merge(repo, "side", no_commit=True)

    _assert_refused(result)
    assert not _git_path(repo, "MERGE_HEAD").exists()
    assert not _file(repo, LOCKED).exists()


def test_git_merge_refuses_diverged_branch_when_it_touches_protected_path(repo):
    _branch(repo, "side", "other.txt", LOCKED)
    _commit(repo, "mine.txt")
    before = _head(repo)

    _assert_refused(git_merge(repo, "side", no_ff=True))
    assert _head(repo) == before


def test_git_merge_succeeds_when_only_unprotected_paths_change(repo):
    _branch(repo, "side", "other.txt")

    result = git_merge(repo, "side")

    _assert_ok(result)
    assert _file(repo, "other.txt").exists()


def test_git_merge_succeeds_with_warning_when_protected_path_in_flag_mode(repo):
    protect("flag")
    _branch(repo, "side", LOCKED)

    result = git_merge(repo, "side")

    _assert_ok(result)
    assert "Flagged" in result
    assert _file(repo, LOCKED).exists()


def test_git_merge_succeeds_when_no_protected_rules_exist(repo):
    write_policy("version = 1\n")
    _branch(repo, "side", LOCKED)

    _assert_ok(git_merge(repo, "side"))
    assert _file(repo, LOCKED).exists()


def test_git_cherry_pick_refuses_single_commit_when_it_touches_protected_path(repo):
    (sha,) = _branch(repo, "side", LOCKED)
    before = _head(repo)

    result = git_cherry_pick(repo, sha)

    _assert_refused(result)
    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_cherry_pick_refuses_range_when_any_commit_touches_protected_path(repo):
    base = _head(repo)
    _branch(repo, "side", "other.txt", LOCKED)
    before = _head(repo)

    result = git_cherry_pick(repo, f"{base}..side")

    _assert_refused(result)
    assert _head(repo) == before
    assert not _file(repo, "other.txt").exists()


@needs_pick_git
def test_git_cherry_pick_succeeds_when_commit_touches_only_unprotected_paths(repo):
    (sha,) = _branch(repo, "side", "other.txt")

    result = git_cherry_pick(repo, sha)

    _assert_ok(result)
    assert _file(repo, "other.txt").exists()


def test_git_cherry_pick_succeeds_when_no_protected_rules_exist(repo):
    write_policy("version = 1\n")
    (sha,) = _branch(repo, "side", LOCKED)

    _assert_ok(git_cherry_pick(repo, sha))
    assert _file(repo, LOCKED).exists()


def test_git_rebase_refuses_when_replayed_commits_touch_protected_path(repo):
    _branch(repo, "up", "other.txt")
    _commit(repo, LOCKED)
    before = _head(repo)

    result = git_rebase(repo, "up")

    _assert_refused(result)
    assert _head(repo) == before


def test_git_rebase_refuses_root_when_history_touches_protected_path(repo):
    before = _head(repo)

    _assert_refused(git_rebase(repo, root=True))
    assert _head(repo) == before


def test_git_rebase_succeeds_when_upstream_protected_change_is_reviewed(repo):
    (locked,) = _branch(repo, "up", LOCKED)
    publish(repo, locked)
    _commit(repo, "mine.txt")

    result = git_rebase(repo, "up")

    _assert_ok(result)
    assert _file(repo, LOCKED).exists()
    assert _file(repo, "mine.txt").exists()


def test_git_rebase_refuses_when_upstream_protected_change_is_unreviewed(repo):
    _branch(repo, "up", LOCKED)
    _commit(repo, "mine.txt")
    before = _head(repo)

    result = git_rebase(repo, "up")

    _assert_refused(result)
    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_rebase_succeeds_when_no_protected_rules_exist(repo):
    write_policy("version = 1\n")
    _branch(repo, "up", "other.txt")
    _commit(repo, LOCKED)

    _assert_ok(git_rebase(repo, "up"))


def _conflicting_pick(repo: Repo) -> str:
    """Stop a cherry-pick of an unprotected commit on a conflict; returns the pick's sha."""
    (sha,) = _branch(repo, "side", "plain.txt")
    _commit(repo, "plain.txt", "mine\n")
    # Raw git: the setup must not depend on the cherry-pick gate's git minimum.
    with pytest.raises(GitCommandError):
        repo.git.cherry_pick(sha)
    return sha


def test_git_continue_refuses_cherry_pick_when_staged_index_touches_protected_path(
    repo,
):
    _conflicting_pick(repo)
    _write(repo, "plain.txt", "resolved\n")
    _write(repo, LOCKED)
    repo.git.add("-A")
    before = _head(repo)

    result = git_continue(repo, "cherry-pick")

    _assert_refused(result)
    assert _head(repo) == before
    assert _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_continue_refuses_when_remaining_todo_commit_touches_protected_path(repo):
    (locked_sha,) = _branch(repo, "locked", LOCKED)
    _conflicting_pick(repo)
    todo = _git_path(repo, "sequencer") / "todo"
    todo.parent.mkdir(exist_ok=True)
    todo.write_text(f"pick {locked_sha} later\n")
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")
    before = _head(repo)

    result = git_continue(repo, "cherry-pick")

    _assert_refused(result)
    assert _head(repo) == before
    assert _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_continue_succeeds_when_resolution_touches_only_unprotected_paths(repo):
    _conflicting_pick(repo)
    _write(repo, "plain.txt", "resolved\n")
    repo.git.add("plain.txt")

    result = git_continue(repo, "cherry-pick")

    _assert_ok(result)
    assert not _git_path(repo, "CHERRY_PICK_HEAD").exists()


def test_git_continue_succeeds_when_no_protected_rules_exist(repo):
    write_policy("version = 1\n")
    _conflicting_pick(repo)
    _write(repo, "plain.txt", "resolved\n")
    _write(repo, LOCKED)
    repo.git.add("-A")

    _assert_ok(git_continue(repo, "cherry-pick"))


def test_sequencer_todo_paths_returns_replayed_commit_paths_when_rebase_todo_present(
    repo,
):
    locked, other, merged = (
        _branch(repo, "a", LOCKED)[0],
        _branch(repo, "b", "other.txt")[0],
        _branch(repo, "c", "third.txt")[0],
    )
    todo = _git_path(repo, "rebase-merge") / "git-rebase-todo"
    todo.parent.mkdir()
    todo.write_text(
        "# comment\n\nlabel onto\nreset onto\nbreak\nnoop\n"
        f"fixup -C {locked} subject\n"
        f"merge -C {merged} branch # Merge\n"
        f"update-ref refs/heads/x\nreword {other} subject\n"
    )

    assert sequencer_todo_paths(repo, "rebase") == [LOCKED, "other.txt", "third.txt"]


def test_sequencer_todo_paths_returns_empty_when_todo_file_missing(repo):
    assert sequencer_todo_paths(repo, "rebase") == []
    assert sequencer_todo_paths(repo, "cherry-pick") == []
