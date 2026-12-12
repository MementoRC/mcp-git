"""Tools that move refs, the index or stashes wait for the repository gate lock (#375)."""

import threading
from unittest.mock import Mock

import pytest
from git import Repo

from mcp_server_git.git import _gate_lock
from mcp_server_git.git._gate_lock import repo_gate_lock
from mcp_server_git.identity.refusal import GATE_LOCK_TIMEOUT
from mcp_server_git.lean.registry_git import _register_git_tools
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import install_github, make_repo, protect

SERIALIZED_TOOLS = [
    "git_reset",
    "git_push",
    "git_stash_push",
    "git_stash_drop",
    "git_create_branch",
    "git_checkout",
    "git_update_index",
    "git_abort",
    "git_pull",
]


class _Interface:
    def __init__(self) -> None:
        self.tool_registry: dict = {}

    def register_tool(self, tool_def) -> None:
        self.tool_registry[tool_def.name] = tool_def


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    monkeypatch.setattr(_gate_lock, "WAIT_SECONDS", 0.3)
    return make_repo(tmp_path / "work")


@pytest.mark.parametrize("name", SERIALIZED_TOOLS)
def test_registered_tool_returns_lock_timeout_when_another_call_holds_the_gate(
    repo, name
):
    interface = _Interface()
    _register_git_tools(interface, git_service=Mock())
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with repo_gate_lock(repo):
            held.set()
            release.wait(10)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert held.wait(10)
        result = interface.tool_registry[name].implementation(
            repo_path=str(repo.working_tree_dir)
        )
    finally:
        release.set()
        worker.join(10)
    assert isinstance(result, ToolFailure)
    assert result.startswith(GATE_LOCK_TIMEOUT)
