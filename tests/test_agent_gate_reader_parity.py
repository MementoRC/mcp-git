"""Reader hardening (#383): policy.toml / detected.toml strictness and slug scope."""

import os
from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git._gate_slug import repo_slugs
from mcp_server_git.identity.agent_gate import (
    AgentGatePolicyError,
    detected_path,
    detected_repos,
    gate_dir,
    policy_path,
    shared_policy,
)
from mcp_server_git.identity.agent_gate.detected import DetectedGateError
from mcp_server_git.identity.agent_gate.globs import matches_any
from tests._agent_gate_helpers import make_repo, write_policy

RULE = '[[protected]]\nrepo = "a/b"\nmode = "deny"\n'


@pytest.mark.parametrize(
    "rule",
    [RULE, RULE + "paths = []\n"],
    ids=["missing-paths", "empty-paths"],
)
def test_shared_policy_raises_when_protected_paths_is_empty(rule):
    write_policy("version = 1\n" + rule)
    with pytest.raises(AgentGatePolicyError, match="non-empty"):
        shared_policy()


@pytest.mark.parametrize("version", ["1.0", "true", '"1"', "2"])
def test_shared_policy_raises_when_version_is_not_integer_one(version):
    write_policy(f"version = {version}\n")
    with pytest.raises(AgentGatePolicyError, match="version"):
        shared_policy()


@pytest.mark.parametrize(
    "glob",
    ["/etc/passwd", "~/x", "~", "../x", "a/../b", "a/.."],
)
def test_shared_policy_raises_when_glob_is_absolute_home_or_dotdot(glob):
    write_policy(f'version = 1\n{RULE}paths = ["{glob}"]\n')
    with pytest.raises(AgentGatePolicyError, match="paths"):
        shared_policy()


def test_shared_policy_accepts_when_glob_only_contains_dots_in_names():
    write_policy(f'version = 1\n{RULE}paths = ["a..b/**", ".github"]\n')
    assert shared_policy().protected[0].paths == ("a..b/**", ".github")


@pytest.mark.parametrize(
    ("glob", "stored", "path"),
    [
        ("./src/**", "src/**", "src/a.py"),
        ("src//x.py", "src/x.py", "src/x.py"),
        ("src/./x.py", "src/x.py", "src/x.py"),
        ("./src/", "src", "src/a.py"),
    ],
)
def test_shared_policy_protects_path_when_glob_has_dot_or_empty_segments(
    glob, stored, path
):
    write_policy(f'version = 1\n{RULE}paths = ["{glob}"]\n')
    rule = shared_policy().protected[0]
    assert rule.paths == (stored,)
    assert matches_any(rule.patterns, path)


@pytest.mark.parametrize("glob", [".", "./", "//", ""])
def test_shared_policy_raises_when_glob_is_empty_after_normalisation(glob):
    write_policy(f'version = 1\n{RULE}paths = ["{glob}"]\n')
    with pytest.raises(AgentGatePolicyError, match="paths"):
        shared_policy()


def test_shared_policy_raises_when_gate_dir_is_a_file():
    gate_dir().parent.mkdir(parents=True, exist_ok=True)
    gate_dir().write_text("not a directory", encoding="utf-8")
    with pytest.raises(AgentGatePolicyError, match="unreadable"):
        shared_policy()


def _replace_same_size_and_mtime(path: Path, text: str) -> None:
    """Atomically swap *path* for *text* of equal size, keeping its mtime_ns."""
    before = path.stat()
    assert len(text.encode()) == before.st_size
    tmp = path.with_name("replacement.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(tmp, path)
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert after.st_ino != before.st_ino


def test_shared_policy_reloads_when_file_replaced_with_same_size_and_mtime():
    write_policy('version = 1\n[gated]\nrepos = ["a/aa"]\n')
    assert shared_policy().gated_repos == {"a/aa"}
    _replace_same_size_and_mtime(
        policy_path(), 'version = 1\n[gated]\nrepos = ["b/bb"]\n'
    )
    assert shared_policy().gated_repos == {"b/bb"}


def _detected_text(slug: str) -> str:
    return f'version = 1\n[repos."{slug}"]\ndetected_at = "2026-01-01T00:00:00+00:00"\n'


def test_detected_repos_reloads_when_file_replaced_with_same_size_and_mtime():
    path = detected_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_detected_text("a/aa"), encoding="utf-8")
    assert detected_repos() == {"a/aa"}
    _replace_same_size_and_mtime(path, _detected_text("b/bb"))
    assert detected_repos() == {"a/aa", "b/bb"}


def test_detected_repos_raises_when_gate_dir_is_a_file():
    gate_dir().parent.mkdir(parents=True, exist_ok=True)
    gate_dir().write_text("not a directory", encoding="utf-8")
    with pytest.raises(DetectedGateError):
        detected_repos()


def test_repo_slugs_resolves_when_slug_is_on_non_origin_remote_via_insteadof(tmp_path):
    repo = make_repo(tmp_path / "r", url="https://github.com/other/thing.git")
    repo.git.config("url.https://github.com/.insteadOf", "gh:")
    repo.create_remote("upstream", "gh:acme/widget.git")
    assert isinstance(repo, Repo)
    slugs = [s.lower() for s in repo_slugs(repo)]
    assert "acme/widget" in slugs
    assert "other/thing" in slugs
