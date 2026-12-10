"""Nobody pushes to main or development (board oracle-git-configuration seq 84)."""

import pytest
from git import Repo

from mcp_server_git.git._push_ops import git_push
from mcp_server_git.identity.refusal import PROTECTED_BRANCH_PUSH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import make_repo

HINT = (
    "Nobody pushes to main or development; open a PR to development "
    "(development PRs to main)."
)


@pytest.fixture
def remote(tmp_path):
    """A bare remote already holding main and development (seeded directly)."""
    bare = tmp_path / "remote.git"
    Repo.init(bare, bare=True, initial_branch="main")
    seed = make_repo(tmp_path / "seed", url=None, branch="main")
    seed.create_remote("origin", str(bare))
    seed.git.push("origin", "main:main", "main:development")
    return bare


@pytest.fixture
def repo(tmp_path, remote) -> Repo:
    clone = Repo.clone_from(str(remote), tmp_path / "work", branch="main")
    with clone.config_writer() as config:
        config.set_value("user", "name", "Tester")
        config.set_value("user", "email", "t@example.com")
    clone.git.checkout("-b", "feature")
    return clone


def _heads(remote) -> dict[str, str]:
    refs = Repo(remote).git.for_each_ref("--format=%(refname) %(objectname)")
    return dict(line.split() for line in refs.splitlines())


def _assert_refused(result, ref: str) -> None:
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_BRANCH_PUSH_REFUSED)
    assert f"target={ref}" in result
    assert HINT in result


@pytest.mark.parametrize(
    ("kwargs", "ref"),
    [
        ({"branch": "main"}, "refs/heads/main"),
        ({"branch": "development"}, "refs/heads/development"),
        ({"branch": "main", "force": True}, "refs/heads/main"),
        ({"branch": "main", "force_with_lease": True}, "refs/heads/main"),
        ({"branch": "main", "dry_run": True}, "refs/heads/main"),
        ({"branch": "main", "set_upstream": True}, "refs/heads/main"),
        ({"branch": "main", "delete": True}, "refs/heads/main"),
        ({"branch": "development", "delete": True}, "refs/heads/development"),
        ({"branch": "HEAD:main"}, "refs/heads/main"),
        ({"branch": "+feature:development"}, "refs/heads/development"),
        ({"refspec": "HEAD:main"}, "refs/heads/main"),
        ({"refspec": "feature:main"}, "refs/heads/main"),
        ({"refspec": "+feature:main"}, "refs/heads/main"),
        ({"refspec": "feature:refs/heads/main"}, "refs/heads/main"),
        ({"refspec": "+HEAD:refs/heads/development"}, "refs/heads/development"),
        ({"refspec": ":main"}, "refs/heads/main"),
        ({"refspec": ":development", "force": True}, "refs/heads/development"),
        ({"refspec": "main"}, "refs/heads/main"),
        ({"refspec": "heads/main"}, "refs/heads/main"),
        ({"refspec": "refs/heads/*:refs/heads/*"}, "refs/heads/*"),
        ({"refspec": "feature:HEAD"}, "refs/heads/HEAD"),
    ],
)
def test_git_push_refuses_when_destination_is_main_or_development(
    repo, remote, kwargs, ref
):
    before = _heads(remote)
    result = git_push(repo, "origin", **kwargs)
    _assert_refused(result, ref)
    assert _heads(remote) == before


@pytest.mark.parametrize("flag", ["--all", "--mirror", "--tags"])
def test_git_push_refuses_when_branch_is_an_option_like_target(repo, remote, flag):
    before = _heads(remote)
    result = git_push(repo, "origin", branch=flag)
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_BRANCH_PUSH_REFUSED)
    assert _heads(remote) == before


def test_git_push_refuses_when_bare_push_is_from_main_with_upstream_main(repo, remote):
    repo.git.checkout("main")
    assert repo.git.rev_parse("--abbrev-ref", "@{upstream}") == "origin/main"
    repo.git.commit("--allow-empty", "-m", "local", "--no-gpg-sign")
    before = _heads(remote)
    _assert_refused(git_push(repo), "refs/heads/main")
    assert _heads(remote) == before


def test_git_push_refuses_when_bare_push_is_from_local_development(repo, remote):
    repo.git.checkout("-b", "development", "origin/development")
    _assert_refused(git_push(repo), "refs/heads/development")


def test_git_push_pushes_own_branch_when_bare_push_tracks_upstream_main(repo, remote):
    repo.git.branch("--set-upstream-to=origin/main", "feature")
    result = git_push(repo)
    assert result.startswith("✅ Successfully pushed feature")
    heads = _heads(remote)
    assert "refs/heads/feature" in heads
    assert heads["refs/heads/main"] == repo.git.rev_parse("origin/main")


@pytest.mark.parametrize(
    ("kwargs", "ref"),
    [
        ({"branch": "feature"}, "refs/heads/feature"),
        ({"branch": "feature", "force_with_lease": True}, "refs/heads/feature"),
        ({"branch": "feature", "set_upstream": True}, "refs/heads/feature"),
        ({"branch": "HEAD"}, "refs/heads/feature"),
        ({"refspec": "HEAD:feature"}, "refs/heads/feature"),
        ({"refspec": "feature:refs/heads/mainline"}, "refs/heads/mainline"),
        ({"refspec": "feature:maintenance"}, "refs/heads/maintenance"),
    ],
)
def test_git_push_pushes_when_destination_is_not_protected(repo, remote, kwargs, ref):
    result = git_push(repo, "origin", **kwargs)
    assert not isinstance(result, ToolFailure), result
    assert result.startswith("✅")
    heads = _heads(remote)
    assert heads[ref] == repo.git.rev_parse("feature")
    assert heads["refs/heads/main"] == repo.git.rev_parse("origin/main")


@pytest.mark.parametrize("spec", [":", "+:", "feature:"])
def test_git_push_refuses_when_refspec_is_matching_branches(repo, remote, spec):
    before = _heads(remote)
    result = git_push(repo, "origin", refspec=spec)
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_BRANCH_PUSH_REFUSED)
    assert _heads(remote) == before


@pytest.mark.parametrize("flag", ["--all", "--mirror", "--tags"])
def test_git_push_refuses_when_remote_is_an_option_like_target(repo, remote, flag):
    before = _heads(remote)
    result = git_push(repo, flag, branch="feature")
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_BRANCH_PUSH_REFUSED)
    assert _heads(remote) == before


def test_git_push_deletes_feature_branch_when_delete_targets_unprotected_branch(
    repo, remote
):
    git_push(repo, "origin", branch="feature")
    result = git_push(repo, "origin", branch="feature", delete=True)
    assert result.startswith("✅ Successfully deleted")
    assert "refs/heads/feature" not in _heads(remote)


def test_git_push_refuses_before_any_transport_when_remote_is_github_https(tmp_path):
    repo = make_repo(tmp_path / "w", branch="main")
    result = git_push(repo, "origin", branch="main")
    _assert_refused(result, "refs/heads/main")
