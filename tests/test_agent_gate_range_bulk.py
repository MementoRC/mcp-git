"""The bulk ``diff-tree --stdin`` scan returns what the old per-commit loop did.

The reference functions below are the pre-#378 implementation, commit by
commit, run against the same real repository.
"""

import pytest
from git import GitCommandError, Repo

from mcp_server_git.git._incoming_paths import sequencer_todo_paths
from mcp_server_git.git._range_paths import full_commit_shas, range_paths, union_paths
from mcp_server_git.identity.refusal import IdentityRefused
from tests._agent_gate_helpers import commit_all, make_repo
from tests.test_agent_gate_history_ops import _commit, _git_path, _write

_NAMES = ["--no-renames", "--name-only", "-z"]


def _split(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


def _parents(repo: Repo, sha: str) -> list[str]:
    return repo.git.rev_list("--parents", "-n", "1", sha).split()[1:]


def _old_commit(repo: Repo, sha: str) -> set[str]:
    parents = _parents(repo, sha)
    if len(parents) < 2:
        return set(
            _split(repo.git.diff_tree("-r", "--root", "--no-commit-id", *_NAMES, sha))
        )
    return {
        p for parent in parents for p in _split(repo.git.diff(*_NAMES, parent, sha))
    }


def _old_range_commit(repo: Repo, sha: str) -> set[str]:
    if len(_parents(repo, sha)) < 2:
        return _old_commit(repo, sha)
    return set(_split(repo.git.diff_tree("-c", "-r", "--no-commit-id", *_NAMES, sha)))


def _old_range(repo: Repo, new: str, *nots: str) -> list[str]:
    revs = repo.git.rev_list(new, "--not", *nots).split()
    return sorted({p for sha in revs for p in _old_range_commit(repo, sha)})


def _old_union(repo: Repo, shas: list[str]) -> list[str]:
    return sorted({p for sha in shas for p in _old_commit(repo, sha)})


@pytest.fixture
def history(tmp_path) -> tuple[Repo, str]:
    """Root..HEAD with a rename, a deletion, and an evil conflict-resolving merge."""
    repo = make_repo(tmp_path / "work", url=None)
    _commit(repo, "a.txt", "one\n")
    repo.git.mv("a.txt", "docs/locked/a.txt")
    commit_all(repo, "rename a into locked")
    repo.git.checkout("-b", "side")
    _commit(repo, "plain.txt", "side\n")
    _commit(repo, "side-only.txt")
    repo.git.checkout("feature")
    _commit(repo, "plain.txt", "mine\n")
    repo.git.rm("docs/locked/keep.txt")
    commit_all(repo, "delete keep")
    with pytest.raises(GitCommandError):  # the conflict is the setup
        repo.git.merge("--no-ff", "side")
    _write(repo, "plain.txt", "resolved\n")
    _write(repo, "evil.txt", "only in the merge\n")
    commit_all(repo, "merge side, evilly")
    _commit(repo, "after.txt")
    return repo, repo.head.commit.hexsha


def test_range_paths_returns_old_loop_result_when_range_has_merge_and_rename(history):
    repo, head = history
    root = repo.git.rev_list("--max-parents=0", head).split()[0]

    assert range_paths(repo, head, root) == _old_range(repo, head, root)
    assert "evil.txt" in range_paths(repo, head, root)
    assert {"a.txt", "docs/locked/a.txt"} <= set(range_paths(repo, head, root))


def test_range_paths_returns_old_loop_result_when_range_includes_root(history):
    repo, head = history
    side = repo.commit("side").hexsha

    assert range_paths(repo, head) == _old_range(repo, head)
    assert range_paths(repo, head, side) == _old_range(repo, head, side)


def test_union_paths_returns_old_loop_result_when_list_has_merge_and_root(history):
    repo, head = history
    shas = repo.git.rev_list(head).split()

    assert union_paths(repo, shas) == _old_union(repo, shas)


def test_union_paths_returns_old_loop_result_when_mainline_given(history):
    repo, head = history
    merge = repo.commit(f"{head}^").hexsha
    expected = sorted(_split(repo.git.diff(*_NAMES, f"{merge}^1", merge)))

    assert union_paths(repo, [merge], mainline=1) == expected
    assert "side-only.txt" in expected


def test_sequencer_todo_paths_returns_full_sha_result_when_todo_uses_short_shas(
    history,
):
    repo, head = history
    shas = repo.git.rev_list("-n", "4", head).split()
    todo = _git_path(repo, "rebase-merge") / "git-rebase-todo"
    todo.parent.mkdir()
    todo.write_text("".join(f"pick {sha[:9]} subject\n" for sha in shas))

    assert sequencer_todo_paths(repo, "rebase") == _old_union(repo, shas)


def test_full_commit_shas_raises_refusal_when_name_is_not_a_commit(history):
    repo, _ = history

    with pytest.raises(IdentityRefused):
        full_commit_shas(repo, ["0000000"])
