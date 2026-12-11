"""git_commit and git_stash_pop run under the repository gate lock (#375)."""

import threading
from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _gate_lock
from mcp_server_git.git._commit_ops import git_commit
from mcp_server_git.git._gate_lock import repo_gate_lock
from mcp_server_git.git._stash_ops import git_stash_pop
from mcp_server_git.identity.refusal import GATE_LOCK_TIMEOUT
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import make_repo, protect


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    protect("deny")
    monkeypatch.setattr(_gate_lock, "WAIT_SECONDS", 0.3)
    return make_repo(tmp_path / "work")


def _hold(repo: Repo):
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with repo_gate_lock(repo):
            held.set()
            release.wait(10)

    worker = threading.Thread(target=hold)
    worker.start()
    assert held.wait(10)
    return release, worker


def test_git_commit_returns_timeout_when_another_thread_holds_the_gate_lock(repo):
    (Path(str(repo.working_tree_dir)) / "plain2.txt").write_text("x\n")
    repo.git.add("-A")
    before = repo.head.commit.hexsha
    release, worker = _hold(repo)
    try:
        result = git_commit(repo, message="m", gpg_key_id="K")
    finally:
        release.set()
        worker.join(10)
    assert isinstance(result, ToolFailure)
    assert result.startswith(GATE_LOCK_TIMEOUT)
    assert repo.head.commit.hexsha == before


def test_git_stash_pop_returns_timeout_when_another_thread_holds_the_gate_lock(repo):
    (Path(str(repo.working_tree_dir)) / "plain.txt").write_text("edited\n")
    repo.git.stash("push")
    release, worker = _hold(repo)
    try:
        result = git_stash_pop(repo)
    finally:
        release.set()
        worker.join(10)
    assert isinstance(result, ToolFailure)
    assert result.startswith(GATE_LOCK_TIMEOUT)
    assert len(repo.git.stash("list").splitlines()) == 1
