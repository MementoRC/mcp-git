"""Reviewed commits are read from GitHub, never from local refs or repo config.

"GitHub" is a local bare repo reached through the monkeypatched ``_github_url``.
"""

import pytest
from git import Repo

from mcp_server_git.git import _incoming_paths, _reviewed_refs
from mcp_server_git.git._incoming_paths import sequencer_todo_paths
from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._rebase_ops import git_rebase
from mcp_server_git.git._remote_ops import git_fetch, git_pull
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import (
    SLUG_URL,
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
    _file,
    _git_path,
    _head,
    _write,
)


@pytest.fixture(autouse=True)
def _fresh_cache():
    _reviewed_refs.reset_cache()
    yield
    _reviewed_refs.reset_cache()


@pytest.fixture
def github(tmp_path, monkeypatch):
    return install_github(tmp_path, monkeypatch)


@pytest.fixture
def repo(tmp_path, github) -> Repo:
    protect("deny")
    return make_repo(tmp_path / "work")


def test_git_merge_allows_content_when_it_is_on_github_development(repo):
    (locked,) = _branch(repo, "side", LOCKED)
    publish(repo, locked)
    _commit(repo, "mine.txt")

    _assert_ok(git_merge(repo, "origin/development"))

    assert _file(repo, LOCKED).exists()


def test_git_merge_refuses_when_origin_main_is_forged_with_update_ref(repo):
    (locked,) = _branch(repo, "side", LOCKED)
    repo.git.update_ref("refs/remotes/origin/main", locked)
    before = _head(repo)

    _assert_refused(git_merge(repo, "origin/main"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_merge_refuses_when_origin_main_is_forged_through_git_fetch(repo):
    _branch(repo, "x", LOCKED)
    repo.git.remote("set-url", "origin", str(repo.working_dir))
    repo.git.remote("add", "gh", SLUG_URL)
    fetched = git_fetch(repo, "origin", "+refs/heads/x:refs/remotes/origin/main")
    assert not isinstance(fetched, ToolFailure)
    assert repo.commit("refs/remotes/origin/main").hexsha == repo.commit("x").hexsha
    before = _head(repo)

    _assert_refused(git_merge(repo, "origin/main"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_merge_refuses_when_insteadof_in_repo_config_points_at_another_repo(
    repo, github, tmp_path
):
    (locked,) = _branch(repo, "side", LOCKED)
    evil = tmp_path / "evil.git"
    Repo.init(evil, bare=True)
    repo.git.push(str(evil), f"{locked}:refs/heads/development")
    repo.git.config(f"url.{evil}.insteadOf", str(github))
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before
    assert not _file(repo, LOCKED).exists()


def test_git_merge_refuses_with_hint_when_github_is_unreachable(
    repo, tmp_path, monkeypatch
):
    (locked,) = _branch(repo, "side", LOCKED)
    publish(repo, locked)
    monkeypatch.setattr(
        _reviewed_refs, "_github_url", lambda slug: str(tmp_path / "missing.git")
    )
    before = _head(repo)

    result = git_merge(repo, "side")

    _assert_refused(result)
    assert "could not be verified against GitHub" in result
    assert _head(repo) == before


def test_git_merge_skips_github_lookup_when_no_protected_path_is_touched(
    repo, monkeypatch
):
    calls: list[str] = []
    real = _reviewed_refs.reviewed_lookup

    def counting(repo_, slugs):
        calls.append("lookup")
        return real(repo_, slugs)

    monkeypatch.setattr(_incoming_paths, "reviewed_lookup", counting)
    _branch(repo, "plain", "other.txt")
    _assert_ok(git_merge(repo, "plain"))
    assert calls == []

    _branch(repo, "locked", LOCKED)
    _assert_refused(git_merge(repo, "locked"))
    assert calls == ["lookup"]


def test_git_rebase_refuses_when_branch_name_is_also_a_tag(repo):
    (topic,) = _branch(repo, "topic", "other.txt")
    _branch(repo, "up", "up.txt")
    repo.create_tag("topic", ref=_head(repo))
    before = _head(repo)

    result = git_rebase(repo, "up", branch="topic")

    assert isinstance(result, ToolFailure)
    assert "tag" in result
    assert _head(repo) == before
    assert repo.commit("refs/heads/topic").hexsha == topic


def _with_pull_source(repo: Repo) -> None:
    repo.git.remote("set-url", "origin", str(repo.working_dir))
    repo.git.remote("add", "gh", SLUG_URL)


def test_git_pull_refuses_when_deny_rules_apply(repo):
    _with_pull_source(repo)
    before = _head(repo)

    result = git_pull(repo, "origin", "feature")

    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert "git_fetch then git_merge or git_rebase" in result
    assert _head(repo) == before


def test_git_pull_proceeds_with_warning_when_only_flag_rules_apply(repo):
    protect("flag")
    _with_pull_source(repo)

    result = git_pull(repo, "origin", "feature")

    assert not isinstance(result, ToolFailure)
    assert result.startswith("✅")
    assert "git_pull is not checked" in result


def test_git_merge_refuses_when_head_renamed_file_into_protected_dir(repo):
    base = _commit(repo, "a.txt", "one\ntwo\nthree\n")
    repo.git.checkout("-b", "side")
    _write(repo, "a.txt", "one\ntwo\nthree\nfour\n")
    commit_all(repo, "edit a")
    repo.git.checkout("feature")
    repo.git.mv("a.txt", "docs/locked/a.txt")
    commit_all(repo, "move a under locked")
    before = _head(repo)
    assert repo.commit("side").parents[0].hexsha == base

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before
    assert (_file(repo, "docs/locked/a.txt")).read_text() == "one\ntwo\nthree\n"


def _write_rebase_todo(repo: Repo, text: str) -> None:
    todo = _git_path(repo, "rebase-merge") / "git-rebase-todo"
    todo.parent.mkdir(exist_ok=True)
    todo.write_text(text)


def test_sequencer_todo_paths_refuses_when_reset_targets_a_sha(repo):
    sha = _head(repo)
    _write_rebase_todo(repo, f"reset {sha}\n")

    with pytest.raises(IdentityRefused):
        sequencer_todo_paths(repo, "rebase")


def test_sequencer_todo_paths_refuses_when_reset_targets_an_undefined_label(repo):
    _write_rebase_todo(repo, "t nowhere\n")

    with pytest.raises(IdentityRefused):
        sequencer_todo_paths(repo, "rebase")


def test_sequencer_todo_paths_allows_reset_when_label_defined_earlier(repo):
    _write_rebase_todo(repo, "label x\nreset x\nreset onto\n")

    assert sequencer_todo_paths(repo, "rebase") == []
