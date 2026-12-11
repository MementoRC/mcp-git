"""The repository gate lock: cross-process, cross-thread, reentrant, bounded."""

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from git import Repo

import mcp_server_git
from mcp_server_git.git import _gate_lock, _merge_cmd, _rebase_ops
from mcp_server_git.git._gate_lock import LOCK_NAME, common_dir, repo_gate_lock
from mcp_server_git.git._merge_cmd import git_merge
from mcp_server_git.git._protected_paths import gated_call
from mcp_server_git.git._rebase_ops import git_rebase
from mcp_server_git.identity.refusal import GATE_LOCK_TIMEOUT
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import install_github, make_repo, protect, write_policy
from tests.test_agent_gate_history_ops import (
    _assert_refused,
    _branch,
    _commit,
    _head,
)

_HOLDER = """
import sys
from git import Repo
from mcp_server_git.git._gate_lock import repo_gate_lock
with repo_gate_lock(Repo(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.read()
"""


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    monkeypatch.setattr(_gate_lock, "WAIT_SECONDS", 0.3)
    return make_repo(tmp_path / "work")


def _gated_ok(repo: Repo) -> str:
    return gated_call(repo, lambda: ["plain.txt"], lambda: "ran")


def test_gated_call_returns_timeout_when_another_process_holds_the_lock(repo):
    src = str(Path(mcp_server_git.__file__).resolve().parents[1])
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(repo.working_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": src},
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"

        result = _gated_ok(repo)

        assert isinstance(result, ToolFailure)
        assert result.startswith(GATE_LOCK_TIMEOUT)
    finally:
        holder.communicate("", timeout=20)
    assert _gated_ok(repo) == "ran"


def test_gated_call_returns_timeout_when_another_thread_holds_the_lock(repo):
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with repo_gate_lock(repo):
            held.set()
            release.wait(10)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert held.wait(10)

        result = _gated_ok(repo)

        assert isinstance(result, ToolFailure)
        assert result.startswith(GATE_LOCK_TIMEOUT)
    finally:
        release.set()
        worker.join(10)
    assert _gated_ok(repo) == "ran"


def test_gated_call_returns_inner_result_when_nested_on_same_repo(repo):
    result = gated_call(repo, lambda: ["plain.txt"], lambda: _gated_ok(repo))

    assert result == "ran"


def test_gated_call_returns_result_without_lock_file_when_no_rules_apply(repo):
    write_policy("version = 1\n")

    assert _gated_ok(repo) == "ran"
    assert not (common_dir(repo) / LOCK_NAME).exists()


def test_common_dir_returns_same_dir_when_called_from_linked_worktree(repo, tmp_path):
    linked = tmp_path / "linked"
    repo.git.worktree("add", "-b", "wt", str(linked))

    results: list[str] = []
    with repo_gate_lock(repo):  # another thread, through the linked worktree
        worker = threading.Thread(
            target=lambda: results.append(_gated_ok(Repo(linked)))
        )
        worker.start()
        worker.join(10)

    assert common_dir(Repo(linked)) == common_dir(repo)
    assert results[0].startswith(GATE_LOCK_TIMEOUT)


def test_git_rebase_returns_refusal_when_branch_moves_between_check_and_act(
    repo, monkeypatch
):
    (topic,) = _branch(repo, "topic", "topic.txt")
    _branch(repo, "up", "up.txt")
    moved = _commit(repo, "elsewhere.txt")
    real = _rebase_ops.rebase_paths

    def check_then_move(*args, **kwargs):
        paths = real(*args, **kwargs)
        repo.git.update_ref("refs/heads/topic", moved)
        return paths

    monkeypatch.setattr(_rebase_ops, "rebase_paths", check_then_move)
    before = _head(repo)

    result = git_rebase(repo, "up", branch="topic")

    _assert_refused(result)
    assert "moved" in result
    assert repo.commit("refs/heads/topic").hexsha == moved != topic
    assert _head(repo) == before


def test_git_merge_returns_refusal_when_head_moves_between_check_and_act(
    repo, monkeypatch
):
    _branch(repo, "side", "other.txt")
    real = _merge_cmd.merge_paths

    def check_then_commit(*args, **kwargs):
        paths = real(*args, **kwargs)
        _commit(repo, "sneaky.txt")
        return paths

    monkeypatch.setattr(_merge_cmd, "merge_paths", check_then_commit)

    result = git_merge(repo, "side")

    _assert_refused(result)
    assert "HEAD moved" in result
    assert not (Path(str(repo.working_dir)) / "other.txt").exists()
