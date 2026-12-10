"""Real-repo fixtures for the agent-gate tests (no boundary mocks)."""

from pathlib import Path

from git import Repo

from mcp_server_git.identity.agent_gate import policy_path

SLUG_URL = "https://github.com/acme/widget.git"
PROTECTED = """version = 1
[[protected]]
repo = "Acme/Widget"
mode = "{mode}"
paths = ["docs/locked/**", ".github/workflows", "**/secrets.yml"]
"""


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


def staged(repo: Repo) -> list[str]:
    return repo.git.diff("--cached", "--name-only").splitlines()
