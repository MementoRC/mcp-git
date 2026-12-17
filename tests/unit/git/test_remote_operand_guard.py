"""Operand validation for remote-facing and ref-taking tools (real repos, no mocks)."""

import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from mcp_server_git.git._branch_ops import (
    git_branch_list,
    git_checkout,
    git_create_branch,
)
from mcp_server_git.git._bundle_ops import git_bundle_create, git_bundle_verify
from mcp_server_git.git._commit_ops import git_blame, git_log, git_reflog, git_show
from mcp_server_git.git._config_ops import git_config_get, git_config_set
from mcp_server_git.git._diff_ops import git_diff
from mcp_server_git.git._gate_slug import repo_slugs
from mcp_server_git.git._operand_guard import OperandRefused, refuse_option_like
from mcp_server_git.git._push_ops import git_push
from mcp_server_git.git._remote_ops import (
    git_clone,
    git_fetch,
    git_pull,
    git_remote_add,
    git_remote_get_url,
    git_remote_remove,
    git_remote_rename,
    git_remote_set_url,
)
from mcp_server_git.git._remote_url import effective_remote_urls
from mcp_server_git.git._staging_ops import git_add, git_reset
from mcp_server_git.git._submodule_ops import git_submodule_add, git_submodule_update
from mcp_server_git.git._tag_ops import git_tag_create
from mcp_server_git.git._transport_auth import remote_transport_auth
from mcp_server_git.git.models import GitFetch, GitPull, GitRemoteAdd, GitRemoteRemove
from mcp_server_git.git.operations_extended import (
    git_restore,
    git_worktree_add,
    git_worktree_move,
    git_worktree_remove,
)
from mcp_server_git.utils.git_import import Repo


def _run(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Repo, Path]:
    """A working clone with a local bare remote named origin."""
    bare = tmp_path / "remote.git"
    work = tmp_path / "work"
    _run(tmp_path, "init", "--bare", "-b", "trunk", str(bare))
    work.mkdir()
    _run(work, "init", "-b", "trunk")
    _run(work, "config", "user.email", "t@example.com")
    _run(work, "config", "user.name", "T")
    _run(work, "config", "commit.gpgsign", "false")
    (work / "a.txt").write_text("a\n")
    _run(work, "add", "a.txt")
    _run(work, "commit", "-m", "init")
    _run(work, "remote", "add", "origin", str(bare))
    _run(work, "push", "origin", "trunk")
    _run(work, "branch", "--set-upstream-to=origin/trunk", "trunk")
    _run(work, "branch", "feature/x")
    _run(work, "tag", "v1.0")
    return Repo(work), tmp_path / "marker"


def _payloads(marker: Path) -> list[str]:
    return [
        f"--upload-pack=touch {marker}",
        "-c",
        "--config=core.pager=x",
        " --upload-pack=x",
        "a\nb",
        "a\x00b",
    ]


@pytest.mark.parametrize("field", ["remote", "branch"])
def test_git_pull_refuses_option_like_operand_when_repo_has_remote(pair, field):
    repo, marker = pair
    for bad in _payloads(marker):
        result = git_pull(repo, **{field: bad})
        assert "refused" in str(result)
    assert not marker.exists()


@pytest.mark.parametrize("field", ["remote", "branch"])
def test_git_fetch_refuses_option_like_operand_when_repo_has_remote(pair, field):
    repo, marker = pair
    for bad in _payloads(marker):
        result = git_fetch(repo, **{field: bad})
        assert "refused" in str(result)
    assert not marker.exists()


def test_git_pull_succeeds_when_names_are_ordinary(pair):
    repo, _ = pair
    assert "Successfully pulled" in git_pull(repo, "origin", "trunk", ff_only=True)


def test_git_fetch_succeeds_when_names_are_ordinary(pair):
    repo, _ = pair
    assert "Successfully fetched" in git_fetch(repo, "origin", "trunk", prune=True)
    assert "Successfully fetched" in git_fetch(repo)


def test_git_fetch_accepts_dash_inside_name_when_remote_is_hyphenated(pair):
    repo, _ = pair
    work = Path(repo.working_dir)
    url = repo.git.remote("get-url", "origin")
    _run(work, "remote", "add", "my-remote", url)
    assert "Successfully fetched" in git_fetch(repo, "my-remote", "trunk")
    assert repo.git.rev_parse("--verify", "refs/remotes/my-remote/trunk")
    assert "Successfully pulled" in git_pull(repo, "my-remote", "trunk")


def test_git_fetch_fetches_slash_branch_when_branch_exists_remotely(pair):
    repo, _ = pair
    work = Path(repo.working_dir)
    _run(work, "push", "origin", "feature/x")
    assert "Successfully fetched" in git_fetch(repo, "origin", "feature/x")


def test_git_fetch_fetches_tag_when_tag_exists_remotely(pair):
    repo, _ = pair
    _run(Path(repo.working_dir), "push", "origin", "v1.0")
    assert "Successfully fetched" in git_fetch(repo, "origin", "v1.0")


def test_remote_transport_auth_raises_when_remote_is_option_like(pair):
    repo, marker = pair
    with pytest.raises(OperandRefused):
        remote_transport_auth(repo, f"--upload-pack=touch {marker}")
    assert not marker.exists()


def test_effective_remote_urls_raises_when_remote_is_option_like(pair):
    repo, marker = pair
    with pytest.raises(OperandRefused):
        effective_remote_urls(repo, f"--upload-pack=touch {marker}")
    with pytest.raises(OperandRefused):
        effective_remote_urls(None, "--upload-pack=x")
    assert not marker.exists()


def test_effective_remote_urls_returns_url_when_remote_is_configured(pair):
    repo, _ = pair
    assert effective_remote_urls(repo, "origin")[0].endswith("remote.git")


def test_refuse_option_like_accepts_none_and_plain_names():
    refuse_option_like("branch", None)
    for ok in ("origin", "feature/x", "v1.0", "my-remote", "a-b-"):
        refuse_option_like("branch", ok)


def test_models_raise_when_remote_or_branch_is_option_like():
    with pytest.raises(ValidationError):
        GitPull(repo_path=".", remote="--upload-pack=x")
    with pytest.raises(ValidationError):
        GitPull(repo_path=".", branch="-c")
    with pytest.raises(ValidationError):
        GitFetch(repo_path=".", remote="--config=x")
    with pytest.raises(ValidationError):
        GitFetch(repo_path=".", branch=" -x")
    with pytest.raises(ValidationError):
        GitRemoteAdd(repo_path=".", name="--x", url="u")
    with pytest.raises(ValidationError):
        GitRemoteRemove(repo_path=".", name="--x")


def test_models_accept_ordinary_names_when_names_have_inner_dash():
    assert GitPull(repo_path=".", remote="my-remote", branch="feature/x").remote
    assert GitFetch(repo_path=".").remote == "origin"


def test_remote_management_refuses_option_like_operands_when_repo_has_remote(pair):
    repo, marker = pair
    bad = f"--upload-pack=touch {marker}"
    for result in (
        git_remote_add(repo, bad, "u"),
        git_remote_add(repo, "n", bad),
        git_remote_remove(repo, bad),
        git_remote_rename(repo, bad, "x"),
        git_remote_rename(repo, "origin", bad),
        git_remote_set_url(repo, bad, "u"),
        git_remote_set_url(repo, "origin", bad),
        git_remote_get_url(repo, bad),
    ):
        assert "refused" in str(result)
    assert "origin" in repo.git.remote().split()


def test_remote_management_still_works_when_names_are_ordinary(pair):
    repo, _ = pair
    assert "added" in git_remote_add(repo, "my-remote", "https://example.com/r.git")
    assert "my-remote" in git_remote_get_url(repo, "my-remote")
    assert "renamed" in git_remote_rename(repo, "my-remote", "other-remote")
    assert "set URL" in git_remote_set_url(
        repo, "other-remote", "https://example.com/s.git"
    )
    assert "removed" in git_remote_remove(repo, "other-remote")


def test_git_clone_refuses_when_url_branch_or_target_is_option_like(tmp_path):
    marker = tmp_path / "marker"
    results = [
        git_clone(f"--upload-pack=touch {marker}", str(tmp_path / "c1")),
        git_clone("x", str(tmp_path / "c2"), branch="--upload-pack=x"),
        git_clone("x", "a\nb"),
    ]
    for result in results:
        assert "refused" in str(result)
    assert not marker.exists()


def test_git_clone_succeeds_when_url_is_local_path(pair, tmp_path):
    repo, _ = pair
    target = tmp_path / "cloned"
    url = repo.git.remote("get-url", "origin")
    assert "Cloned" in git_clone(url, str(target))


def test_git_show_refuses_option_like_revision_when_output_flag_given(pair, tmp_path):
    repo, _ = pair
    out = tmp_path / "out.txt"
    assert "refused" in str(git_show(repo, f"--output={out}"))
    assert not out.exists()
    assert "init" in git_show(repo, "HEAD")


def test_git_log_refuses_option_like_branch_when_flag_given(pair, tmp_path):
    repo, _ = pair
    out = tmp_path / "out.txt"
    assert "refused" in str(git_log(repo, branch=f"--output={out}"))
    assert not out.exists()
    assert "init" in git_log(repo, branch="feature/x")


def test_git_diff_refuses_option_like_operands_when_flag_given(pair, tmp_path):
    repo, _ = pair
    out = tmp_path / "out.txt"
    bad = f"--output={out}"
    assert "refused" in str(git_diff(repo, target=bad))
    assert "refused" in str(git_diff(repo, commit_range=bad))
    assert "refused" in str(git_diff(repo, base_commit=bad, target_commit="HEAD"))
    assert not out.exists()


def test_git_create_branch_and_checkout_refuse_option_like_names_when_repo_clean(pair):
    repo, _ = pair
    assert "refused" in str(git_create_branch(repo, "--orphan"))
    assert "refused" in str(git_create_branch(repo, "ok", start_point="-x"))
    assert "refused" in str(git_create_branch(repo, "ok", base_branch="--detach"))
    assert "refused" in str(git_checkout(repo, "--orphan", orphan=True))
    assert "refused" in str(git_checkout(repo, "-b"))
    assert "Created" in git_create_branch(repo, "my-branch")


def test_git_tag_create_refuses_option_like_names_when_repo_clean(pair):
    repo, _ = pair
    assert "refused" in str(git_tag_create(repo, "--force"))
    assert "refused" in str(git_tag_create(repo, "ok-tag", commit_ish="--x"))


def test_git_worktree_add_refuses_option_like_operands_when_repo_clean(pair, tmp_path):
    repo, _ = pair
    assert "Invalid" in str(git_worktree_add(repo, "-x"))
    assert "Invalid" in str(
        git_worktree_add(repo, str(tmp_path / "wt"), new_branch="--detach")
    )
    assert "Invalid" in str(
        git_worktree_add(repo, str(tmp_path / "wt"), commit_ish="--x")
    )
    assert "Invalid" in str(git_worktree_remove(repo, "--force"))
    assert "Invalid" in str(git_worktree_move(repo, "--force", str(tmp_path / "wt")))
    assert "Invalid" in str(git_worktree_move(repo, str(tmp_path / "wt"), "-x"))


def test_git_submodule_add_and_update_refuse_option_like_operands_when_repo_clean(pair):
    repo, marker = pair
    bad = f"--upload-pack=touch {marker}"
    url = "https://example.com/r.git"
    assert "Invalid URL scheme" in str(git_submodule_add(repo, bad, "sub"))
    for result in (
        git_submodule_add(repo, url, f"-c core.sshCommand=touch {marker}"),
        git_submodule_add(repo, url, "sub", branch=bad),
        git_submodule_update(repo, paths=[bad]),
    ):
        assert "refused" in str(result)
    assert "refused" in str(git_submodule_add(repo, url, "-x"))
    assert "refused" in str(git_submodule_update(repo, paths=["-x"]))
    assert not marker.exists()


def test_git_config_refuses_option_like_key_when_repo_clean(pair):
    repo, marker = pair
    bad = f"--file={marker}"
    assert "Invalid config key" in str(git_config_set(repo, bad, "v"))
    assert "Invalid config key" in str(git_config_get(repo, "-c"))
    assert not marker.exists()


def test_git_config_set_stores_value_literally_when_value_is_option_like(pair):
    repo, marker = pair
    for value in ("--add", "--global", f"-c core.sshCommand=touch {marker}"):
        assert "Config set" in git_config_set(repo, "test.val", value)
        assert repo.git.config("--local", "--get-all", "test.val") == value
    assert not marker.exists()


def test_git_branch_list_refuses_option_like_contains_when_repo_clean(pair):
    repo, marker = pair
    assert "refused" in str(git_branch_list(repo, contains=f"--output={marker}"))
    assert "refused" in str(git_branch_list(repo, contains="-x"))
    assert "trunk" in git_branch_list(repo, contains="HEAD")
    assert not marker.exists()


def test_git_blame_and_reflog_refuse_option_like_operands_when_repo_clean(pair):
    repo, marker = pair
    assert "refused" in str(git_blame(repo, f"--output={marker}"))
    assert "refused" in str(git_reflog(repo, ref=f"--output={marker}"))
    assert "Blame for a.txt" in git_blame(repo, "a.txt")
    assert not marker.exists()


def test_staging_ops_refuse_option_like_paths_when_repo_clean(pair):
    repo, marker = pair
    bad = f"--upload-pack=touch {marker}"
    assert "refused" in str(git_add(repo, files=[bad]))
    assert "refused" in str(git_add(repo, patterns=["-A"]))
    assert "refused" in str(git_reset(repo, files=["-x"]))
    assert "refused" in str(git_reset(repo, target=bad))
    assert "refused" in str(git_restore(repo, [bad]))
    assert not marker.exists()


def test_git_bundle_refuses_option_like_paths_when_repo_clean(pair):
    repo, marker = pair
    assert "refused" in str(git_bundle_create(repo, f"--output={marker}"))
    assert "refused" in str(git_bundle_verify(repo, f"--output={marker}"))
    assert not marker.exists()


def test_git_push_refuses_option_like_operands_when_repo_has_remote(pair):
    repo, marker = pair
    bad = f"--receive-pack=touch {marker}"
    assert "refused" in str(git_push(repo, remote=bad))
    assert "refused" in str(git_push(repo, branch=bad))
    assert "refused" in str(git_push(repo, refspec=bad))
    lease = git_push(
        repo, branch="feature/x", force_with_lease=True, force_with_lease_expect=bad
    )
    assert "refused" in str(lease)
    assert not marker.exists()


def test_repo_slugs_keeps_option_like_remote_names_when_config_holds_them(pair):
    repo, marker = pair
    work = Path(repo.working_dir)
    _run(work, "remote", "set-url", "origin", "https://github.com/o/open.git")
    _run(work, "config", "remote.-x.url", "https://github.com/o/protected.git")
    _run(work, "config", "remote.pushDefault", "-x")
    slugs = repo_slugs(repo)
    assert "o/open" in slugs
    assert "o/protected" in slugs
    assert not marker.exists()


def test_git_clone_accepts_dash_prefixed_target_when_relative(
    pair, tmp_path, monkeypatch
):
    repo, _ = pair
    monkeypatch.chdir(tmp_path)
    url = repo.git.remote("get-url", "origin")
    assert "Cloned" in git_clone(url, "-work")
    assert (tmp_path / "-work" / ".git").exists()


def test_git_create_branch_ignores_base_branch_when_start_point_given(pair):
    repo, _ = pair
    result = git_create_branch(repo, "ok", base_branch="--detach", start_point="trunk")
    assert "Created" in result
