"""Review follow-ups of the gate lock: serialized tools, OSError, branch identity."""

import errno
import threading

import pytest
from git import Repo

from mcp_server_git.git import _gate_lock, _rule_exemption
from mcp_server_git.git._gate_lock import LOCK_NAME, common_dir, repo_gate_lock
from mcp_server_git.git._merge_cmd import _merge_unmoved
from mcp_server_git.git._protected_paths import serialized
from mcp_server_git.git._rebase_ops import _rebase_unmoved
from mcp_server_git.identity.refusal import (
    GATE_LOCK_TIMEOUT,
    GATE_LOCK_UNAVAILABLE,
    PROTECTED_PATH_REFUSED,
    IdentityRefused,
)
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._agent_gate_helpers import install_github, make_repo, protect, write_policy


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    install_github(tmp_path, monkeypatch)
    protect("deny")
    monkeypatch.setattr(_gate_lock, "WAIT_SECONDS", 0.3)
    return make_repo(tmp_path / "work")


def _op(repo: Repo, **kwargs: str) -> str:
    return "ran " + ",".join(f"{k}={v}" for k, v in sorted(kwargs.items()))


def test_serialized_returns_timeout_when_another_thread_holds_the_lock(repo):
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with repo_gate_lock(repo):
            held.set()
            release.wait(10)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert held.wait(10)

        result = serialized(_op)(repo, name="x")

        assert isinstance(result, ToolFailure)
        assert result.startswith(GATE_LOCK_TIMEOUT)
    finally:
        release.set()
        worker.join(10)
    assert serialized(_op)(repo, name="x") == "ran name=x"


def test_serialized_returns_result_without_lock_file_when_no_rules_apply(repo):
    write_policy("version = 1\n")

    assert serialized(_op)(repo) == "ran "
    assert not (common_dir(repo) / LOCK_NAME).exists()


def test_serialized_keeps_function_name_when_wrapping_a_tool():
    assert serialized(_op).__name__ == "_op"


def test_repo_gate_lock_raises_unavailable_when_no_file_lock_exists(repo, monkeypatch):
    monkeypatch.setattr(_gate_lock, "fcntl", None)

    with pytest.raises(IdentityRefused) as caught, repo_gate_lock(repo):
        pytest.fail("the lock must not be granted without a cross-process layer")

    assert caught.value.code == GATE_LOCK_UNAVAILABLE


def test_repo_gate_lock_raises_unavailable_when_flock_fails_with_oserror(
    repo, monkeypatch
):
    def broken(fd: int, op: int) -> None:
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(_gate_lock.fcntl, "flock", broken)

    with pytest.raises(IdentityRefused) as caught, repo_gate_lock(repo):
        pytest.fail("the lock must not be granted when flock fails")

    assert caught.value.code == GATE_LOCK_UNAVAILABLE


def test_common_dir_raises_unavailable_when_resolving_fails_with_oserror(
    repo, monkeypatch
):
    def broken(*args, **kwargs):
        raise OSError(errno.ENOENT, "git not found")

    monkeypatch.setattr(type(repo.git), "execute", broken)

    with pytest.raises(IdentityRefused) as caught:
        common_dir(repo)

    assert caught.value.code == GATE_LOCK_UNAVAILABLE


def _switch_to_sibling_at_same_commit(repo: Repo) -> str:
    """Check out another branch at HEAD's commit; return the original branch."""
    original = repo.active_branch.name
    repo.git.branch("sibling")
    repo.git.checkout("sibling")
    return original


def test_merge_unmoved_returns_refusal_when_other_branch_is_at_same_commit(repo):
    head = repo.head.commit.hexsha
    original = _switch_to_sibling_at_same_commit(repo)

    result = _merge_unmoved(repo, head, [head], original)

    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert "checked-out branch changed" in result


def test_rebase_unmoved_returns_refusal_when_other_branch_is_at_same_commit(repo):
    head = repo.head.commit.hexsha
    original = _switch_to_sibling_at_same_commit(repo)

    result = _rebase_unmoved(repo, None, head, [head], original)

    assert isinstance(result, ToolFailure)
    assert result.startswith(PROTECTED_PATH_REFUSED)
    assert "checked-out branch changed" in result


def test_lookup_by_slug_returns_incomplete_when_budget_is_spent(repo, monkeypatch):
    monkeypatch.setattr(_rule_exemption, "LOOKUP_BUDGET", -1.0)
    calls: list[str] = []

    def lookup(_repo, slugs):
        calls.extend(slugs)
        return ["tip"], True

    owners = {"a.txt": frozenset({"o/one", "o/two"})}

    by_slug, complete = _rule_exemption.lookup_by_slug(repo, owners, lookup)

    assert calls == []
    assert complete is False
    assert by_slug == {"o/one": (), "o/two": ()}


def test_lookup_by_slug_returns_every_slug_when_budget_is_ample(repo):
    owners = {"a.txt": frozenset({"o/one", "o/two"})}

    by_slug, complete = _rule_exemption.lookup_by_slug(
        repo, owners, lambda _r, slugs: ([f"tip-{slugs[0]}"], True)
    )

    assert complete is True
    assert by_slug == {"o/one": ("tip-o/one",), "o/two": ("tip-o/two",)}
