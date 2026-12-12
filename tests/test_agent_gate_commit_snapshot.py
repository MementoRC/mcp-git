"""git_commit commits exactly the tree that was checked (#375 item 2)."""

import os
import subprocess
from pathlib import Path

import pytest
from git import GitCommandError, Repo

from mcp_server_git.git import _commit_ops, _commit_snapshot, _protected_paths
from mcp_server_git.git._commit_ops import git_commit
from mcp_server_git.git._commit_runner import CommitProcessResult
from mcp_server_git.git._commit_snapshot import tree_paths
from mcp_server_git.identity.refusal import PROTECTED_PATH_REFUSED
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import commit_all, make_repo, protect, staged

LOCKED = "docs/locked/new.txt"
KEY = "TESTKEY"


@pytest.fixture
def repo(tmp_path) -> Repo:
    return make_repo(tmp_path / "work")


@pytest.fixture
def runs(monkeypatch) -> list[tuple[list[str], dict[str, str]]]:
    """Run the real ``git commit`` (hooks and all) with the signing flag swapped out.

    There is no key in CI, so ``--gpg-sign=KEY`` becomes ``--no-gpg-sign`` at the
    process boundary; the recorded argv still carries the flag the server built.
    """
    seen: list[tuple[list[str], dict[str, str]]] = []

    def run(cmd, cwd, extra_env=None):
        seen.append((list(cmd), dict(extra_env or {})))
        argv = ["--no-gpg-sign" if a.startswith("--gpg-sign=") else a for a in cmd]
        done = subprocess.run(
            argv,
            cwd=cwd,
            env={**os.environ, **(extra_env or {})},
            capture_output=True,
            text=True,
        )
        return CommitProcessResult(done.returncode, done.stdout, done.stderr)

    monkeypatch.setattr(_commit_ops, "run_commit_process", run)
    return seen


def _write(repo: Repo, rel: str, text: str = "x\n") -> None:
    path = Path(str(repo.working_tree_dir)) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _hook(repo: Repo, body: str) -> None:
    hook = Path(repo.git_dir) / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{body}\n")
    hook.chmod(0o755)


def _head_files(repo: Repo) -> list[str]:
    return repo.git.ls_tree("-r", "--name-only", "HEAD").splitlines()


def _commit(repo: Repo, **kwargs) -> str:
    return git_commit(repo, message="m", gpg_key_id=KEY, **kwargs)


def test_git_commit_refuses_and_rolls_back_when_pre_commit_hook_stages_protected_path(
    repo, runs
):
    protect()
    before = repo.head.commit.hexsha
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    _hook(repo, f"mkdir -p docs/locked && echo x > {LOCKED} && git add {LOCKED}")
    result = _commit(repo)
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert LOCKED in result
    assert repo.head.commit.hexsha == before
    assert LOCKED not in _head_files(repo)
    assert staged(repo) == ["plain2.txt"]  # the live index never saw the hook's add


def test_git_commit_keeps_hook_change_and_syncs_index_when_path_is_unprotected(
    repo, runs
):
    protect()
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    _hook(repo, "echo y > formatted.txt && git add formatted.txt")
    result = _commit(repo)
    assert not isinstance(result, ToolFailure)
    assert {"plain2.txt", "formatted.txt"} <= set(_head_files(repo))
    assert staged(repo) == []  # the live index follows HEAD


def test_git_commit_leaves_later_staging_out_when_index_changes_after_the_check(
    repo, runs, monkeypatch
):
    protect()
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    real_check = _protected_paths.check_paths

    def stage_locked_after_check(repo_arg, paths_fn):
        warnings = real_check(repo_arg, paths_fn)
        _write(repo, LOCKED)
        repo.git.add(LOCKED)  # concurrent staging between check and commit
        return warnings

    monkeypatch.setattr(_protected_paths, "check_paths", stage_locked_after_check)
    result = _commit(repo)
    assert not isinstance(result, ToolFailure)
    assert "plain2.txt" in _head_files(repo)
    assert LOCKED not in _head_files(repo)
    assert staged(repo) == [LOCKED]  # still staged, for the next (checked) commit


def test_git_commit_amends_head_with_author_when_staged_paths_are_unprotected(
    repo, runs
):
    protect()
    root = repo.head.commit.hexsha
    _write(repo, "plain2.txt")
    commit_all(repo, "second")
    first = repo.head.commit.hexsha
    _write(repo, "plain.txt", "changed\n")
    repo.git.add("-A")
    result = _commit(repo, amend=True, author="Ann <ann@example.com>")
    assert not isinstance(result, ToolFailure)
    assert "amended" in result
    assert repo.head.commit.hexsha != first
    assert repo.head.commit.parents[0].hexsha == root
    assert repo.head.commit.author.name == "Ann"
    assert repo.git.show("HEAD:plain.txt") == "changed"


def test_git_commit_refuses_when_root_amend_deletes_protected_path_in_real_commit(
    repo, runs
):
    protect()
    repo.git.rm("docs/locked/keep.txt")
    result = _commit(repo, amend=True)
    assert isinstance(result, ToolFailure)
    assert "docs/locked/keep.txt" in result
    assert runs == []


def test_git_commit_signs_from_private_index_when_a_rule_applies(repo, runs):
    protect()
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    assert not isinstance(_commit(repo), ToolFailure)
    cmd, env = runs[0]
    assert f"--gpg-sign={KEY}" in cmd
    index = Path(env["GIT_INDEX_FILE"])
    assert index != Path(repo.git_dir) / "index"
    assert not index.parent.exists()  # the temp dir is gone afterwards


def _wrap_commit(monkeypatch, before=None, after=None, fail=False) -> None:
    """Run *before*/*after* around the real commit; *fail* reports it as failed."""
    real = _commit_ops.run_commit_process

    def run(cmd, cwd, extra_env=None):
        if before:
            before()
        done = real(cmd, cwd, extra_env)
        if after:
            after()
        if fail:
            return CommitProcessResult(1, done.stdout, "forced failure")
        return done

    monkeypatch.setattr(_commit_ops, "run_commit_process", run)


def _stage_locked_hook(repo: Repo) -> None:
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    _hook(repo, f"mkdir -p docs/locked && echo x > {LOCKED} && git add {LOCKED}")


def test_git_commit_refuses_and_rolls_back_when_failed_commit_already_moved_head(
    repo, runs, monkeypatch
):
    protect()
    before = repo.head.commit.hexsha
    _stage_locked_hook(repo)
    _wrap_commit(monkeypatch, fail=True)  # e.g. a timeout after the commit landed
    result = _commit(repo)
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert repo.head.commit.hexsha == before


def test_git_commit_refuses_when_head_is_unreadable_after_the_commit(
    repo, runs, monkeypatch
):
    protect()
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    state = {"committed": False}
    real_rev = _commit_snapshot._rev

    def rev(repo_arg, spec):
        if state["committed"] and spec == "HEAD":
            return None
        return real_rev(repo_arg, spec)

    monkeypatch.setattr(_commit_snapshot, "_rev", rev)
    _wrap_commit(monkeypatch, after=lambda: state.update(committed=True))
    result = _commit(repo)
    assert isinstance(result, ToolFailure)
    assert "could not read HEAD" in result


def test_git_commit_refuses_without_rollback_when_head_moved_before_the_commit(
    repo, runs, monkeypatch
):
    protect()
    _write(repo, "second.txt")
    commit_all(repo, "second")
    first = repo.head.commit.parents[0].hexsha
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    _wrap_commit(monkeypatch, before=lambda: repo.git.reset("--soft", first))
    result = _commit(repo)
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert "HEAD moved" in result
    assert repo.head.commit.parents[0].hexsha == first  # not rolled back


def test_git_commit_keeps_concurrent_commit_when_hook_change_is_refused_late(
    repo, runs, monkeypatch
):
    protect()
    _stage_locked_hook(repo)

    def concurrent_commit() -> None:
        repo.git.commit("--allow-empty", "--no-verify", "--no-gpg-sign", "-m", "other")

    _wrap_commit(monkeypatch, after=concurrent_commit)
    result = _commit(repo)
    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert repo.head.commit.message.strip() == "other"


def test_git_commit_keeps_late_staging_when_index_is_synced_after_hook_change(
    repo, runs, monkeypatch
):
    protect()
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    _hook(repo, "echo y > formatted.txt && git add formatted.txt")

    def stage_late() -> None:
        _write(repo, "late.txt")
        repo.git.add("late.txt")

    _wrap_commit(monkeypatch, after=stage_late)
    result = _commit(repo)
    assert not isinstance(result, ToolFailure)
    assert "formatted.txt" in _head_files(repo)
    assert staged(repo) == ["late.txt"]


def test_tree_paths_raises_when_diff_fails_although_head_exists(repo):
    with pytest.raises(GitCommandError):
        tree_paths(repo, "0" * 40)


def test_tree_paths_lists_every_path_when_branch_is_unborn(tmp_path):
    fresh = Repo.init(tmp_path / "fresh", initial_branch="feature")
    _write(fresh, "a.txt")
    fresh.git.add("-A")
    tree = fresh.git.write_tree().strip()
    assert tree_paths(fresh, tree) == ["a.txt"]


def test_git_commit_uses_live_index_when_no_rule_applies(repo, runs):
    _write(repo, "plain2.txt")
    repo.git.add("-A")
    assert not isinstance(_commit(repo), ToolFailure)
    cmd, env = runs[0]
    assert f"--gpg-sign={KEY}" in cmd
    assert "GIT_INDEX_FILE" not in env
