"""Protected-path checks: commit time and early feedback, plus slug resolution."""

import logging
from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _commit_ops
from mcp_server_git.git._apply_cmd import git_apply
from mcp_server_git.git._commit_ops import git_commit
from mcp_server_git.git._gate_slug import repo_slug
from mcp_server_git.git._staging_ops import git_add
from mcp_server_git.git._stash_ops import git_stash_pop
from mcp_server_git.git.operations_extended import git_restore, git_rm
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import (
    commit_all,
    make_repo,
    protect,
    staged,
    write_policy,
)

LOCKED = "docs/locked/new.txt"


@pytest.fixture
def repo(tmp_path) -> Repo:
    return make_repo(tmp_path / "work")


def _path(repo: Repo, rel: str) -> Path:
    return Path(str(repo.working_tree_dir)) / rel


def _touch(repo: Repo, rel: str, text: str = "x\n") -> None:
    _path(repo, rel).parent.mkdir(parents=True, exist_ok=True)
    _path(repo, rel).write_text(text)


def _assert_refused(result, *needles: str) -> None:
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    for needle in needles:
        assert needle in result


@pytest.fixture
def committed(monkeypatch):
    """Replace the real (GPG-signing) commit; records that it ran."""
    calls: list[tuple] = []

    def fake(*args):
        calls.append(args)
        return "✅ Commit abc created"

    monkeypatch.setattr(_commit_ops, "_git_commit_once", fake)
    return calls


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/widget.git",
        "https://github.com/acme/widget",
        "https://user@github.com/acme/widget.git",
        "git@github.com:acme/widget.git",
        "ssh://git@github.com/acme/widget.git",
        "ssh://git@github.com:22/acme/widget.git",
    ],
)
def test_repo_slug_resolves_owner_repo_when_origin_uses_common_url_forms(tmp_path, url):
    assert repo_slug(make_repo(tmp_path / "w", url)) == "acme/widget"


def test_repo_slug_resolves_when_origin_is_rewritten_by_insteadof(tmp_path):
    repo = make_repo(tmp_path / "w", "gh:acme/widget")
    repo.git.config("url.https://github.com/.insteadOf", "gh:")
    assert repo_slug(repo) == "acme/widget"


def test_repo_slug_resolves_when_repo_is_a_linked_worktree(tmp_path):
    main = make_repo(tmp_path / "main")
    main.git.worktree("add", "-b", "wt", str(tmp_path / "wt"))
    assert repo_slug(Repo(tmp_path / "wt")) == "acme/widget"


def test_repo_slug_falls_back_to_branch_push_remote_when_origin_is_absent(tmp_path):
    repo = make_repo(tmp_path / "w", url=None)
    repo.create_remote("fork", "git@github.com:acme/widget.git")
    repo.git.config("branch.feature.pushRemote", "fork")
    assert repo_slug(repo) == "acme/widget"


def test_repo_slug_returns_none_when_no_remote_resolves(tmp_path):
    assert repo_slug(make_repo(tmp_path / "w", url=None)) is None
    assert repo_slug(make_repo(tmp_path / "v", "/srv/git/widget.git")) is None


def test_git_commit_refuses_when_staged_path_is_protected(repo, committed):
    protect()
    _touch(repo, LOCKED)
    _touch(repo, "plain2.txt")
    repo.git.add("-A")
    result = git_commit(repo, message="m")
    _assert_refused(
        result,
        LOCKED,
        "1 protected path(s)",
        "edit agent-gate policy.toml by hand",
        "oracle-git-configuration",
    )
    assert "plain2.txt" not in result
    assert committed == []


def test_git_commit_refuses_when_file_is_renamed_into_protected_dir(repo, committed):
    protect()
    repo.git.mv("plain.txt", "docs/locked/moved.txt")
    _assert_refused(git_commit(repo, message="m"), "docs/locked/moved.txt")


def test_git_commit_refuses_when_file_is_renamed_out_of_protected_dir(repo, committed):
    protect()
    repo.git.mv("docs/locked/keep.txt", "keep.txt")
    _assert_refused(git_commit(repo, message="m"), "docs/locked/keep.txt")


def test_git_commit_refuses_when_staged_change_is_a_deletion(repo, committed):
    protect()
    repo.git.rm("docs/locked/keep.txt")
    _assert_refused(git_commit(repo, message="m"), "docs/locked/keep.txt")


def test_git_commit_refuses_when_amend_would_include_protected_path(repo, committed):
    _touch(repo, LOCKED)
    commit_all(repo, "adds a locked file")
    protect()
    _assert_refused(git_commit(repo, message="m", amend=True), LOCKED)


def test_git_commit_lists_ten_paths_and_count_when_many_are_protected(repo, committed):
    protect()
    for i in range(13):
        _touch(repo, f"docs/locked/f{i:02}.txt")
    repo.git.add("-A")
    result = git_commit(repo, message="m")
    _assert_refused(result, "13 protected path(s)", "f09.txt", "(and 3 more)")
    assert "f10.txt" not in result


def test_git_commit_commits_when_staged_paths_are_unprotected(repo, committed):
    protect()
    _touch(repo, "plain.txt", "changed\n")
    repo.git.add("-A")
    assert git_commit(repo, message="m") == "✅ Commit abc created"
    assert len(committed) == 1


def test_git_commit_warns_and_commits_when_protected_path_is_flag_mode(
    repo, committed, caplog
):
    protect("flag")
    _touch(repo, LOCKED)
    repo.git.add("-A")
    with caplog.at_level(logging.WARNING):
        result = git_commit(repo, message="m")
    assert not isinstance(result, ToolFailure)
    assert result.startswith("✅ Commit abc created")
    assert "⚠️  Flagged: 1 protected path(s) touched (docs/locked/new.txt)" in result
    assert any(
        r.levelno == logging.WARNING and LOCKED in r.getMessage()
        for r in caplog.records
    )
    assert len(committed) == 1


def test_git_commit_commits_when_no_policy_exists(repo, committed):
    _touch(repo, LOCKED)
    repo.git.add("-A")
    assert git_commit(repo, message="m") == "✅ Commit abc created"


def test_git_commit_refuses_fail_closed_when_slug_is_unresolvable(tmp_path, committed):
    repo = make_repo(tmp_path / "w", url=None)
    protect()
    result = git_commit(repo, message="m")
    _assert_refused(result, "cannot resolve")
    assert committed == []


def test_git_commit_commits_when_slug_is_unresolvable_and_no_protected_rules(
    tmp_path, committed
):
    repo = make_repo(tmp_path / "w", url=None)
    write_policy('version = 1\n[gated]\nrepos = ["a/b"]\n')
    assert git_commit(repo, message="m") == "✅ Commit abc created"


def test_git_commit_commits_when_rules_are_for_another_repo(repo, committed):
    write_policy(
        "version = 1\n[[protected]]\nrepo = 'other/repo'\nmode = 'deny'\n"
        "paths = ['**']\n"
    )
    _touch(repo, LOCKED)
    repo.git.add("-A")
    assert git_commit(repo, message="m") == "✅ Commit abc created"


def test_git_commit_refuses_fail_closed_when_policy_is_unreadable(repo, committed):
    write_policy("version = [")
    result = git_commit(repo, message="m")
    _assert_refused(result, "agent-gate policy unreadable")
    assert committed == []


def test_git_add_refuses_and_stages_nothing_when_file_is_protected(repo):
    protect()
    _touch(repo, LOCKED)
    _assert_refused(git_add(repo, files=[LOCKED]), LOCKED)
    assert staged(repo) == []


def test_git_add_refuses_when_pathspec_is_a_directory_holding_protected_files(repo):
    protect()
    _touch(repo, LOCKED)
    _touch(repo, "plain2.txt")
    _assert_refused(git_add(repo, files=["."]), LOCKED)
    assert staged(repo) == []


def test_git_add_refuses_when_tracked_update_touches_protected_file(repo):
    protect()
    _touch(repo, "docs/locked/keep.txt", "edited\n")
    _assert_refused(git_add(repo, update_only=True), "docs/locked/keep.txt")
    assert staged(repo) == []


def test_git_add_stages_when_files_are_unprotected(repo):
    protect()
    _touch(repo, "plain2.txt")
    assert "plain2.txt" in git_add(repo, files=["plain2.txt"])
    assert staged(repo) == ["plain2.txt"]


def test_git_add_warns_when_protected_path_is_flag_mode(repo):
    protect("flag")
    _touch(repo, LOCKED)
    result = git_add(repo, files=[LOCKED])
    assert "⚠️  Flagged: 1 protected path(s)" in result
    assert staged(repo) == [LOCKED]


def test_git_rm_refuses_when_file_is_protected(repo):
    protect()
    _assert_refused(git_rm(repo, "docs/locked/keep.txt"), "docs/locked/keep.txt")
    assert staged(repo) == []


def test_git_rm_removes_when_file_is_unprotected(repo):
    protect()
    assert "Removed" in git_rm(repo, "plain.txt")
    assert staged(repo) == ["plain.txt"]
    assert not _path(repo, "plain.txt").exists()


def test_git_restore_refuses_when_source_brings_in_protected_path(repo):
    protect()
    result = git_restore(repo, ["docs/locked"], source="HEAD")
    _assert_refused(result, "docs/locked/keep.txt")


def test_git_restore_refuses_when_protected_file_exists_only_in_source(repo):
    _touch(repo, "docs/locked/gone.txt", "old\n")
    commit_all(repo, "adds gone.txt")
    repo.git.rm("-q", "docs/locked/gone.txt")  # absent from index and tree
    protect()
    result = git_restore(repo, ["docs/locked/g*"], source="HEAD")
    _assert_refused(result, "docs/locked/gone.txt")
    assert not _path(repo, "docs/locked/gone.txt").exists()


def test_git_restore_unprotected_path_restores_when_source_is_given(repo):
    protect()
    _touch(repo, "plain.txt", "changed\n")
    assert "Restored 1" in git_restore(repo, ["plain.txt"], source="HEAD")
    assert _path(repo, "plain.txt").read_text() == "plain\n"


def test_git_commit_refuses_when_root_amend_deletes_protected_path(tmp_path, committed):
    repo = make_repo(tmp_path / "w")  # one root commit holding docs/locked/keep.txt
    protect()
    repo.git.rm("docs/locked/keep.txt")
    _assert_refused(git_commit(repo, message="m", amend=True), "docs/locked/keep.txt")
    assert committed == []


def test_git_commit_refuses_when_another_remote_still_names_protected_repo(
    repo, committed
):
    repo.create_remote("upstream", "https://github.com/acme/widget.git")
    repo.git.remote("set-url", "origin", "https://github.com/other/thing.git")
    protect()
    _touch(repo, LOCKED)
    repo.git.add("-A")
    _assert_refused(git_commit(repo, message="m"), LOCKED)
    assert committed == []


PATCH = """diff --git a/docs/locked/new.txt b/docs/locked/new.txt
new file mode 100644
--- /dev/null
+++ b/docs/locked/new.txt
@@ -0,0 +1 @@
+hi
"""
RENAME_PATCH = """diff --git a/docs/locked/keep.txt b/keep.txt
similarity index 100%
rename from docs/locked/keep.txt
rename to keep.txt
"""


def test_git_apply_refuses_when_patch_adds_protected_path(repo):
    protect()
    _assert_refused(git_apply(repo, patch_text=PATCH), LOCKED)
    assert not _path(repo, LOCKED).exists()


def test_git_apply_refuses_when_patch_renames_a_protected_path_away(repo):
    protect()
    _assert_refused(git_apply(repo, patch_text=RENAME_PATCH), "docs/locked/keep.txt")


def test_git_apply_applies_when_patch_touches_unprotected_path_only(repo):
    protect()
    patch = PATCH.replace("docs/locked/new.txt", "free.txt")
    assert "Applied patch" in git_apply(repo, patch_text=patch)
    assert _path(repo, "free.txt").read_text() == "hi\n"


def test_git_stash_pop_refuses_when_stash_holds_protected_path(repo):
    _touch(repo, "docs/locked/keep.txt", "edited\n")
    repo.git.stash("push")
    protect()
    result = git_stash_pop(repo)
    _assert_refused(result, "docs/locked/keep.txt")
    assert repo.git.stash("list")  # still stashed


def test_git_stash_pop_pops_when_stash_holds_unprotected_path_only(repo):
    protect()
    _touch(repo, "plain.txt", "edited\n")
    repo.git.stash("push")
    assert "popped" in git_stash_pop(repo)
