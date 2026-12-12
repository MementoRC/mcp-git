"""Protected-path checks on tools that move HEAD or a branch onto other commits (real repos)."""

from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _reviewed_refs as reviewed_refs
from mcp_server_git.git._branch_ops import git_checkout, git_create_branch
from mcp_server_git.git._staging_ops import git_reset
from mcp_server_git.git.operations_extended import (
    git_branch_update,
    git_worktree_add,
)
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

LOCKED = "docs/locked/new.txt"
SAME = "same content\n"


def _reset_hard(repo, ref, tmp_path):
    return git_reset(repo, "hard", ref)


def _reset_soft(repo, ref, tmp_path):
    return git_reset(repo, "soft", ref)


def _checkout(repo, ref, tmp_path):
    return git_checkout(repo, ref)


def _create_branch(repo, ref, tmp_path):
    return git_create_branch(repo, "moved", start_point=ref)


def _branch_update(repo, ref, tmp_path):
    return git_branch_update(repo, "moved", target=ref)


def _worktree_add(repo, ref, tmp_path):
    return git_worktree_add(
        repo, str(tmp_path / "wt"), new_branch="moved", commit_ish=ref
    )


MOVERS = [
    pytest.param(_reset_hard, id="reset_hard"),
    pytest.param(_reset_soft, id="reset_soft"),
    pytest.param(_checkout, id="checkout"),
    pytest.param(_create_branch, id="create_branch"),
    pytest.param(_branch_update, id="branch_update"),
    pytest.param(_worktree_add, id="worktree_add"),
]


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    return make_repo(tmp_path / "work")


def _commit(repo: Repo, rel: str, text: str, message: str = "change") -> str:
    path = Path(str(repo.working_tree_dir)) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    commit_all(repo, f"{message} {rel}")
    return repo.head.commit.hexsha


def _branch(repo: Repo, name: str, rel: str, text: str = SAME) -> str:
    """New branch off HEAD with one commit; HEAD returns to its own branch."""
    home = repo.active_branch.name
    repo.git.checkout("-b", name)
    sha = _commit(repo, rel, text, message=name)
    repo.git.checkout(home)
    return sha


def _head(repo: Repo) -> str:
    return repo.head.commit.hexsha


def _assert_refused(result) -> None:
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)


def _assert_ok(result) -> None:
    assert not isinstance(result, ToolFailure), result
    assert result.startswith("✅")


def _assert_untouched(repo: Repo, tmp_path: Path, before: str) -> None:
    assert _head(repo) == before
    assert repo.active_branch.name == "feature"
    assert "moved" not in [h.name for h in repo.heads]
    assert not (tmp_path / "wt").exists()
    assert not (Path(str(repo.working_tree_dir)) / LOCKED).exists()


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_refuses_when_incoming_touches_protected_path_in_deny_mode(
    repo, tmp_path, mover
):
    _branch(repo, "side", LOCKED)
    before = _head(repo)

    _assert_refused(mover(repo, "side", tmp_path))

    _assert_untouched(repo, tmp_path, before)


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_warns_when_incoming_touches_protected_path_in_flag_mode(
    repo, tmp_path, mover
):
    protect("flag")
    _branch(repo, "side", LOCKED)

    result = mover(repo, "side", tmp_path)

    _assert_ok(result)
    assert "Flagged" in result


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_succeeds_when_incoming_touches_no_protected_path(
    repo, tmp_path, mover
):
    sha = _branch(repo, "side", "other.txt")

    result = mover(repo, "side", tmp_path)

    _assert_ok(result)
    assert "Flagged" not in result
    _assert_landed(repo, tmp_path, mover, sha)


_LANDED = {
    "_reset_hard": lambda repo, tmp: _head(repo),
    "_reset_soft": lambda repo, tmp: _head(repo),
    "_checkout": lambda repo, tmp: _head(repo),
    "_create_branch": lambda repo, tmp: repo.heads["moved"].commit.hexsha,
    "_branch_update": lambda repo, tmp: repo.heads["moved"].commit.hexsha,
    "_worktree_add": lambda repo, tmp: Repo(str(tmp / "wt")).head.commit.hexsha,
}


def _assert_landed(repo: Repo, tmp_path: Path, mover, sha: str) -> None:
    """The mover really moved HEAD, the new branch or the new worktree onto *sha*."""
    assert _LANDED[mover.__name__](repo, tmp_path) == sha


def test_git_create_branch_refuses_when_start_point_touches_protected_path_without_checkout(
    repo,
):
    _branch(repo, "side", LOCKED)
    before = _head(repo)

    result = git_create_branch(repo, "moved", start_point="side", checkout=False)

    _assert_refused(result)
    assert "moved" not in [h.name for h in repo.heads]
    assert _head(repo) == before


def test_git_create_branch_creates_pinned_branch_when_checkout_is_off_and_allowed(
    repo,
):
    sha = _branch(repo, "side", "other.txt")

    _assert_ok(git_create_branch(repo, "moved", start_point="side", checkout=False))

    assert repo.heads["moved"].commit.hexsha == sha
    assert repo.active_branch.name == "feature"


def test_git_reset_refuses_when_replace_ref_hides_protected_commit(repo):
    sha = _branch(repo, "side", LOCKED)
    repo.git.replace(sha, _head(repo))  # the replacement omits the protected change
    before = _head(repo)

    _assert_refused(git_reset(repo, "hard", sha))

    assert _head(repo) == before


def test_git_checkout_sets_upstream_when_branch_exists_only_on_the_remote(repo):
    sha = _branch(repo, "side", "other.txt")
    repo.git.update_ref("refs/remotes/origin/side", sha)
    repo.git.branch("-D", "side")

    _assert_ok(git_checkout(repo, "side"))

    assert _head(repo) == sha
    assert repo.heads["side"].tracking_branch().name == "origin/side"


def test_git_worktree_add_refuses_when_branch_moves_after_the_check(
    repo, tmp_path, monkeypatch
):
    _branch(repo, "side", "other.txt")
    bad = _branch(repo, "evil", LOCKED)
    real = repo.git.worktree
    moved: list[bool] = []

    def worktree_after_race(self, *args, **kwargs):
        if not moved:  # the branch moves right after it was checked
            moved.append(True)
            repo.git.branch("-f", "side", bad)
        return real(*args, **kwargs)

    monkeypatch.setattr(type(repo.git), "worktree", worktree_after_race, raising=False)

    result = git_worktree_add(repo, str(tmp_path / "wt"), branch="side")

    _assert_refused(result)
    assert not (tmp_path / "wt").exists()


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_succeeds_when_no_protected_rules_exist(repo, tmp_path, mover):
    write_policy("version = 1\n")
    _branch(repo, "side", LOCKED)

    _assert_ok(mover(repo, "side", tmp_path))


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_succeeds_when_target_commit_is_reviewed(repo, tmp_path, mover):
    sha = _branch(repo, "side", LOCKED)
    publish(repo, sha)

    result = mover(repo, "side", tmp_path)

    _assert_ok(result)
    assert "Flagged" not in result


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_succeeds_when_content_equals_reviewed_tip_with_other_commit(
    repo, tmp_path, mover
):
    reviewed = _branch(repo, "reviewed", LOCKED)
    publish(repo, reviewed)
    _branch(repo, "side", LOCKED)  # same content, a different (unreviewed) commit
    assert repo.commit("side").hexsha != reviewed

    _assert_ok(mover(repo, "side", tmp_path))


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_refuses_when_content_differs_from_reviewed_tip(
    repo, tmp_path, mover
):
    publish(repo, _branch(repo, "reviewed", LOCKED, "reviewed\n"))
    _branch(repo, "side", LOCKED, "tampered\n")
    before = _head(repo)

    _assert_refused(mover(repo, "side", tmp_path))

    _assert_untouched(repo, tmp_path, before)


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_refuses_when_reviewed_lookup_fails(
    repo, tmp_path, monkeypatch, mover
):
    publish(repo, _branch(repo, "side", LOCKED))
    monkeypatch.setattr(
        reviewed_refs, "_github_url", lambda slug: str(tmp_path / "missing.git")
    )
    before = _head(repo)

    result = mover(repo, "side", tmp_path)

    _assert_refused(result)
    assert "could not be verified" in result
    _assert_untouched(repo, tmp_path, before)


@pytest.mark.parametrize("mover", MOVERS)
def test_head_move_refuses_when_repo_slug_is_unresolvable(tmp_path, monkeypatch, mover):
    install_github(tmp_path, monkeypatch)
    protect("deny")
    no_remote = make_repo(tmp_path / "work", url=None)
    _branch(no_remote, "side", "other.txt")

    _assert_refused(mover(no_remote, "side", tmp_path))


def test_git_reset_refuses_fetched_unreviewed_remote_ref_when_it_touches_protected_path(
    repo, tmp_path
):
    sha = _branch(repo, "side", LOCKED)
    repo.git.update_ref("refs/remotes/origin/side", sha)
    repo.git.branch("-D", "side")
    before = _head(repo)

    _assert_refused(git_reset(repo, "hard", "origin/side"))

    assert _head(repo) == before


def test_git_reset_refuses_option_like_target_when_it_starts_with_dash(repo):
    before = _head(repo)

    result = git_reset(repo, "hard", "--merge")

    assert isinstance(result, ToolFailure)
    assert _head(repo) == before


def test_git_reset_succeeds_when_resetting_files_only(repo):
    _branch(repo, "side", LOCKED)

    result = git_reset(repo, None, "side", ["plain.txt"])

    _assert_ok(result)


def test_git_reset_moves_to_resolved_sha_when_target_allowed(repo):
    sha = _branch(repo, "side", "other.txt")

    _assert_ok(git_reset(repo, "hard", "side"))

    assert _head(repo) == sha


def test_git_checkout_refuses_short_remote_name_when_it_touches_protected_path(
    repo,
):
    sha = _branch(repo, "side", LOCKED)
    repo.git.update_ref("refs/remotes/origin/side", sha)
    repo.git.branch("-D", "side")
    before = _head(repo)

    _assert_refused(git_checkout(repo, "side"))

    assert _head(repo) == before
    assert "side" not in [h.name for h in repo.heads]


def test_git_worktree_add_refuses_when_tree_differs_from_head_in_protected_path(
    repo, tmp_path
):
    base = _head(repo)
    _commit(repo, LOCKED, SAME)  # HEAD now holds a protected file the base lacks
    before = _head(repo)

    result = git_worktree_add(repo, str(tmp_path / "wt"), commit_ish=base)

    _assert_refused(result)
    assert _head(repo) == before
    assert not (tmp_path / "wt").exists()


def test_git_worktree_add_succeeds_when_tree_difference_equals_reviewed_tip(
    repo, tmp_path
):
    base = _head(repo)
    publish(repo, base)
    _commit(repo, LOCKED, SAME)

    _assert_ok(git_worktree_add(repo, str(tmp_path / "wt"), commit_ish=base))
    assert (tmp_path / "wt").is_dir()


def test_git_worktree_add_succeeds_when_it_starts_at_head(repo, tmp_path):
    _assert_ok(git_worktree_add(repo, str(tmp_path / "wt"), new_branch="moved"))
