"""Reviewed exemptions are scoped per rule: each rule honours only its own slug.

The repo matches rules of two slugs (``origin`` = acme/widget, ``up`` =
acme/gadget); each slug's "GitHub" is its own local bare repo.
"""

from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _reviewed_refs
from mcp_server_git.git._incoming_paths import incoming_commit_paths
from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._protected_paths import path_rule_slugs
from mcp_server_git.git._rebase_ops import git_rebase
from mcp_server_git.git._rule_exemption import content_reviewed
from tests._agent_gate_helpers import make_repo, write_policy
from tests.test_agent_gate_history_ops import (
    _assert_ok,
    _assert_refused,
    _branch,
    _commit,
    _file,
    _head,
)

WIDGET, GADGET = "acme/widget", "acme/gadget"
TWO_SLUGS = """version = 1
[[protected]]
repo = "acme/widget"
mode = "deny"
paths = ["docs/locked/**"]

[[protected]]
repo = "acme/gadget"
mode = "deny"
paths = ["secret/**"]
"""
SHARED_RULES = """version = 1
[[protected]]
repo = "acme/widget"
mode = "deny"
paths = ["shared/**"]

[[protected]]
repo = "acme/gadget"
mode = "{gadget_mode}"
paths = ["shared/**"]
"""
GADGET_PATH = "secret/key.txt"
WIDGET_PATH = "docs/locked/new.txt"
SHARED_PATH = "shared/x.txt"


@pytest.fixture(autouse=True)
def _fresh_cache():
    _reviewed_refs.reset_cache()
    yield
    _reviewed_refs.reset_cache()


@pytest.fixture
def githubs(tmp_path, monkeypatch) -> dict[str, Path]:
    bares = {slug: tmp_path / f"{slug.split('/')[1]}.git" for slug in (WIDGET, GADGET)}
    for bare in bares.values():
        Repo.init(bare, bare=True)
    monkeypatch.setattr(
        _reviewed_refs, "_github_url", lambda slug: str(bares[slug.lower()])
    )
    return bares


@pytest.fixture
def repo(tmp_path, githubs) -> Repo:
    write_policy(TWO_SLUGS)
    repo = make_repo(tmp_path / "work")
    repo.create_remote("up", "https://github.com/acme/gadget.git")
    return repo


def _review(repo: Repo, bare: Path, sha: str) -> None:
    repo.git.push(str(bare), f"+{sha}:refs/heads/development")


def _shared(gadget_mode: str) -> None:
    write_policy(SHARED_RULES.format(gadget_mode=gadget_mode))


def test_git_merge_returns_refusal_when_only_other_slug_reviewed_the_path(
    repo, githubs
):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    _review(repo, githubs[WIDGET], sha)
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before
    assert not _file(repo, GADGET_PATH).exists()


def test_git_merge_returns_success_when_owning_slug_reviewed_the_path(repo, githubs):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    _review(repo, githubs[GADGET], sha)

    _assert_ok(git_merge(repo, "side"))

    assert _file(repo, GADGET_PATH).exists()


def test_incoming_commit_paths_returns_reviewed_per_slug_when_slugs_reviewed_differently(
    repo, githubs
):
    shas = _branch(repo, "side", WIDGET_PATH, GADGET_PATH)
    _review(repo, githubs[WIDGET], shas[-1])  # widget reviewed both commits

    result = incoming_commit_paths(repo, shas[-1], _head(repo))

    assert dict(result.reviewed_by) == {WIDGET_PATH: frozenset({WIDGET})}
    assert result.exempt == frozenset({WIDGET_PATH})


def test_content_reviewed_returns_no_slug_when_equal_content_is_in_other_slug_only(
    repo,
):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    owners = path_rule_slugs(repo, [GADGET_PATH])

    reviewed = content_reviewed(repo, sha, owners, {WIDGET: (sha,), GADGET: ()})

    assert owners == {GADGET_PATH: frozenset({GADGET})}
    assert reviewed == {}


def test_content_reviewed_returns_owning_slug_when_its_tip_has_equal_content(repo):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    owners = path_rule_slugs(repo, [GADGET_PATH])

    reviewed = content_reviewed(repo, sha, owners, {GADGET: (sha,)})

    assert reviewed == {GADGET_PATH: frozenset({GADGET})}


def test_git_merge_returns_success_with_warning_when_deny_slug_reviewed_and_flag_slug_not(
    repo, githubs
):
    _shared("flag")
    (sha,) = _branch(repo, "side", SHARED_PATH)
    _review(repo, githubs[WIDGET], sha)

    result = git_merge(repo, "side")

    _assert_ok(result)
    assert "Flagged" in result
    assert _file(repo, SHARED_PATH).exists()


def test_git_merge_returns_refusal_when_flag_slug_reviewed_and_deny_slug_not(
    repo, githubs
):
    _shared("flag")
    (sha,) = _branch(repo, "side", SHARED_PATH)
    _review(repo, githubs[GADGET], sha)
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before


def test_git_merge_returns_success_without_warning_when_both_slugs_reviewed(
    repo, githubs
):
    _shared("flag")
    (sha,) = _branch(repo, "side", SHARED_PATH)
    _review(repo, githubs[WIDGET], sha)
    _review(repo, githubs[GADGET], sha)

    result = git_merge(repo, "side")

    _assert_ok(result)
    assert "Flagged" not in result


def test_git_merge_returns_refusal_when_two_deny_rules_and_one_slug_reviewed(
    repo, githubs
):
    _shared("deny")
    (sha,) = _branch(repo, "side", SHARED_PATH)
    _review(repo, githubs[WIDGET], sha)
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before


def test_git_merge_returns_success_when_two_deny_rules_and_both_slugs_reviewed(
    repo, githubs
):
    _shared("deny")
    (sha,) = _branch(repo, "side", SHARED_PATH)
    _review(repo, githubs[WIDGET], sha)
    _review(repo, githubs[GADGET], sha)

    _assert_ok(git_merge(repo, "side"))


def test_git_rebase_returns_success_with_warning_when_deny_slug_reviewed_and_flag_slug_not(
    repo, githubs
):
    _shared("flag")
    (sha,) = _branch(repo, "up-branch", SHARED_PATH)
    _review(repo, githubs[WIDGET], sha)
    _commit(repo, "mine.txt")

    result = git_rebase(repo, "up-branch")

    _assert_ok(result)
    assert "Flagged" in result
    assert repo.commit("HEAD~1").hexsha == sha
