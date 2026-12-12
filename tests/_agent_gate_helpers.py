"""Real-repo fixtures for the agent-gate tests (no boundary mocks)."""

import re
import subprocess
from pathlib import Path

import pytest
from git import Repo

from mcp_server_git.git import _reviewed_refs as reviewed_refs
from mcp_server_git.git._gate_git_version import MIN_PICK_GIT
from mcp_server_git.identity.agent_gate import policy_path


def _installed_git() -> tuple[int, int]:
    out = subprocess.run(
        ["git", "--version"], capture_output=True, text=True, check=False
    ).stdout
    found = re.search(r"(\d+)\.(\d+)", out)
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


needs_pick_git = pytest.mark.skipif(
    _installed_git() < MIN_PICK_GIT,
    reason="the cherry-pick gate refuses on git older than 2.40 when rules apply",
)

SLUG_URL = "https://github.com/acme/widget.git"
PROTECTED = """version = 1
[[protected]]
repo = "Acme/Widget"
mode = "{mode}"
paths = ["docs/locked/**", ".github/workflows", "**/secrets.yml"]
"""


def apply_ci_like_env(monkeypatch, tmp_path: Path) -> None:
    """Reproduce a CI runner: no signing key, no ~/.gitconfig, signing not enforced.

    The gate runs before signing, so a refusal still comes from
    PROTECTED_PATH_REFUSED; signing is off only so the allowed paths can run.
    """
    from mcp_server_git.git import _filter_ops, _rebase_ops

    empty = tmp_path / "empty.gitconfig"
    empty.write_text("")
    monkeypatch.delenv("GPG_SIGNING_KEY", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Tester")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")
    monkeypatch.setattr(_rebase_ops, "signing_enforced", lambda: False)
    monkeypatch.setattr(_filter_ops, "signing_enforced", lambda: False)


def write_policy(text: str) -> Path:
    path = policy_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def protect(mode: str = "deny") -> Path:
    return write_policy(PROTECTED.format(mode=mode))


def commit_all(repo: Repo, message: str = "seed") -> None:
    repo.git.add("-A")
    repo.git.commit("-m", message, "--no-gpg-sign", "--allow-empty")


def make_repo(path: Path, url: str | None = SLUG_URL, branch: str = "feature") -> Repo:
    """A repo with one seed commit (a locked file and a plain file) and an origin."""
    repo = Repo.init(path, initial_branch=branch)
    with repo.config_writer() as config:
        config.set_value("user", "name", "Tester")
        config.set_value("user", "email", "t@example.com")
        config.set_value("commit", "gpgsign", "false")
    (path / "docs" / "locked").mkdir(parents=True)
    (path / "docs" / "locked" / "keep.txt").write_text("keep\n")
    (path / "plain.txt").write_text("plain\n")
    commit_all(repo)
    if url:
        repo.create_remote("origin", url)
    return repo


def install_github(tmp_path: Path, monkeypatch) -> Path:
    """Model GitHub as a local bare repo: the reviewed-tip lookup reads it."""
    bare = tmp_path / "github.git"
    Repo.init(bare, bare=True)
    monkeypatch.setattr(reviewed_refs, "_github_url", lambda slug: str(bare))
    return bare


def publish(repo: Repo, sha: str, branch: str = "development") -> None:
    """Put *sha* on the "GitHub" bare repo's *branch* and mirror it locally."""
    repo.git.push(
        reviewed_refs._github_url("acme/widget"), f"+{sha}:refs/heads/{branch}"
    )
    repo.git.update_ref(f"refs/remotes/origin/{branch}", sha)


def staged(repo: Repo) -> list[str]:
    return repo.git.diff("--cached", "--name-only").splitlines()
