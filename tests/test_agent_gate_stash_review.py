"""Review follow-ups of git_stash_pop: unchecked new stash, bounded git calls (#375)."""

import stat
import time
from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _stash_ops
from mcp_server_git.git._stash_ops import git_stash_pop
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import make_repo, protect

LOCKED = "docs/locked/keep.txt"


@pytest.fixture
def repo(tmp_path) -> Repo:
    return make_repo(tmp_path / "work")


def _write(repo: Repo, rel: str, text: str) -> None:
    (Path(str(repo.working_tree_dir)) / rel).write_text(text)


def test_git_stash_pop_fails_when_stash_appears_after_check_found_none(
    repo, monkeypatch
):
    protect()
    real_resolve = _stash_ops._resolve_stash
    calls: list[int] = []

    def resolve_then_push_locked_stash(repo_arg, selector):
        found = real_resolve(repo_arg, selector)
        if not calls:  # the check saw no stash; one appears right after
            calls.append(1)
            _write(repo, LOCKED, "evil\n")
            repo.git.stash("push")
        return found

    monkeypatch.setattr(_stash_ops, "_resolve_stash", resolve_then_push_locked_stash)
    result = git_stash_pop(repo)
    assert isinstance(result, ToolFailure)
    assert "no such stash" in result
    assert (Path(str(repo.working_tree_dir)) / LOCKED).read_text() == "keep\n"
    assert len(repo.git.stash("list").splitlines()) == 1  # left untouched


def test_run_git_returns_timeout_result_when_git_hangs(tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    script = fake / "git"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
    monkeypatch.setattr(_stash_ops, "GIT_TIMEOUT_SECONDS", 1)
    started = time.monotonic()
    done = _stash_ops._run_git(["stash", "apply", "abc"], cwd=str(tmp_path))
    assert done.returncode == 124
    assert "timed out" in done.stderr
    assert time.monotonic() - started < 15
