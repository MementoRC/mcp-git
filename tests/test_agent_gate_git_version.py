"""Old git is refused by the merge/rebase/cherry-pick/continue gate when rules apply."""

import pytest
from git import Repo

from mcp_server_git.git import _gate_git_version
from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._rebase_ops import git_cherry_pick, git_continue, git_rebase
from tests._agent_gate_helpers import install_github, make_repo, protect, write_policy
from tests.test_agent_gate_history_ops import (
    _assert_ok,
    _assert_refused,
    _branch,
    _commit,
    _head,
)


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    return make_repo(tmp_path / "work")


@pytest.fixture
def probed(monkeypatch) -> list[tuple[int, int]]:
    """Pretend git reports the last version of the returned list (default 2.37)."""
    versions: list[tuple[int, int]] = [(2, 37)]
    monkeypatch.setattr(_gate_git_version, "_cached", None)
    monkeypatch.setattr(_gate_git_version, "_probe", lambda _repo: versions[-1])
    return versions


def test_git_merge_returns_refusal_naming_minimum_when_git_is_older_than_2_38(
    repo, probed
):
    _branch(repo, "side", "other.txt")
    before = _head(repo)

    result = git_merge(repo, "side")

    _assert_refused(result)
    assert "2.38" in result
    assert _head(repo) == before


def test_git_rebase_returns_refusal_when_git_is_older_than_2_38(repo, probed):
    _branch(repo, "up", "other.txt")
    before = _head(repo)

    _assert_refused(git_rebase(repo, "up"))

    assert _head(repo) == before


def test_git_continue_returns_refusal_when_git_is_older_than_2_38(repo, probed):
    _assert_refused(git_continue(repo, "merge"))


def test_git_cherry_pick_returns_refusal_naming_2_40_when_git_is_2_39(repo, probed):
    probed.append((2, 39))
    (sha,) = _branch(repo, "side", "other.txt")
    before = _head(repo)

    result = git_cherry_pick(repo, sha)

    _assert_refused(result)
    assert "2.40" in result
    assert _head(repo) == before


def test_git_merge_returns_success_when_git_is_old_and_no_rules_apply(repo, probed):
    write_policy("version = 1\n")
    _branch(repo, "side", "other.txt")

    _assert_ok(git_merge(repo, "side"))


def test_git_version_returns_cached_value_when_probed_twice(repo, monkeypatch):
    calls: list[str] = []

    def probe(_repo: Repo) -> tuple[int, int]:
        calls.append("probe")
        return (2, 45)

    monkeypatch.setattr(_gate_git_version, "_cached", None)
    monkeypatch.setattr(_gate_git_version, "_probe", probe)
    _commit(repo, "x.txt")

    assert _gate_git_version.git_version(repo) == (2, 45)
    assert _gate_git_version.git_version(repo) == (2, 45)
    assert calls == ["probe"]


def test_startup_git_report_returns_version_and_path_when_git_is_on_path():
    report = _gate_git_version.startup_git_report()

    assert report.startswith("git: git version ")
    assert " at /" in report


def test_startup_git_report_returns_unavailable_and_refusal_when_git_cannot_run(
    monkeypatch,
):
    def broken(self, *args, **kwargs):
        raise OSError("git not runnable")

    monkeypatch.setattr(_gate_git_version.git.Git, "execute", broken)

    report = _gate_git_version.startup_git_report()

    assert "unavailable (git not runnable)" in report
    assert "refused under rules" in report


def test_gate_status_returns_pick_refusal_when_version_is_2_39():
    assert "cherry-pick" in _gate_git_version._gate_status((2, 39))
    assert "ok" in _gate_git_version._gate_status((2, 40))


def test_git_version_returns_unknown_uncached_when_probe_fails(repo, monkeypatch):
    results = [(0, 0), (2, 45)]
    monkeypatch.setattr(_gate_git_version, "_cached", None)
    monkeypatch.setattr(_gate_git_version, "_probe", lambda _repo: results.pop(0))

    assert _gate_git_version.git_version(repo) == (0, 0)
    assert _gate_git_version.git_version(repo) == (2, 45)
