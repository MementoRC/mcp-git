"""Reviewed exemptions are scoped per rule: slug A's review never exempts B's paths.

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
from mcp_server_git.git._rule_exemption import unreviewed_by_rule
from tests._agent_gate_helpers import make_repo, write_policy
from tests.test_agent_gate_history_ops import (
    _assert_ok,
    _assert_refused,
    _branch,
    _file,
    _head,
)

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
GADGET_PATH = "secret/key.txt"
WIDGET_PATH = "docs/locked/new.txt"


@pytest.fixture(autouse=True)
def _fresh_cache():
    _reviewed_refs.reset_cache()
    yield
    _reviewed_refs.reset_cache()


@pytest.fixture
def githubs(tmp_path, monkeypatch) -> dict[str, Path]:
    bares = {
        slug: tmp_path / f"{slug.split('/')[1]}.git"
        for slug in ("acme/widget", "acme/gadget")
    }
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


def test_git_merge_returns_refusal_when_only_other_slug_reviewed_the_path(
    repo, githubs
):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    _review(repo, githubs["acme/widget"], sha)
    before = _head(repo)

    _assert_refused(git_merge(repo, "side"))

    assert _head(repo) == before
    assert not _file(repo, GADGET_PATH).exists()


def test_git_merge_returns_success_when_owning_slug_reviewed_the_path(repo, githubs):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    _review(repo, githubs["acme/gadget"], sha)

    _assert_ok(git_merge(repo, "side"))

    assert _file(repo, GADGET_PATH).exists()


def test_incoming_commit_paths_returns_exempt_per_rule_when_slugs_reviewed_differently(
    repo, githubs
):
    shas = _branch(repo, "side", WIDGET_PATH, GADGET_PATH)
    _review(repo, githubs["acme/widget"], shas[-1])  # widget reviewed both commits

    result = incoming_commit_paths(repo, shas[-1], _head(repo))

    assert list(result) == [GADGET_PATH]
    assert result.exempt == frozenset({WIDGET_PATH})


def test_unreviewed_by_rule_returns_path_when_equal_content_is_in_other_slug_only(
    repo, githubs
):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    _review(repo, githubs["acme/widget"], sha)
    owners = path_rule_slugs(repo, [GADGET_PATH])

    stale = unreviewed_by_rule(
        repo, sha, owners, {"acme/widget": (sha,), "acme/gadget": ()}, [GADGET_PATH]
    )

    assert owners == {GADGET_PATH: frozenset({"acme/gadget"})}
    assert stale == {GADGET_PATH}


def test_unreviewed_by_rule_returns_empty_when_owning_slug_tip_has_equal_content(
    repo,
):
    (sha,) = _branch(repo, "side", GADGET_PATH)
    owners = path_rule_slugs(repo, [GADGET_PATH])

    stale = unreviewed_by_rule(
        repo, sha, owners, {"acme/gadget": (sha,)}, [GADGET_PATH]
    )

    assert stale == set()
