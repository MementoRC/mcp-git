"""
Characterization tests for git_push on GitHub HTTPS remotes (issue #255).

These paths need a credential/network boundary, so the repo is a mock and the
only patched collaborator is ``subprocess.run`` (the system-git fallback). The token source is driven through the
``GITHUB_TOKEN`` environment variable. An authenticated push goes through
``repo.git.push(..., env=<grant>)`` (socket credential helper, #303/#362).
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from git.exc import GitCommandError

from mcp_server_git.git._git_exe import git_executable
from mcp_server_git.git.operations import git_push
from mcp_server_git.identity.credential_wire import ENV_NONCE, ENV_SOCKET

URL = "https://github.com/owner/repo.git"


@pytest.fixture()
def https_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    repo = MagicMock()
    repo.working_dir = str(tmp_path)
    repo.active_branch.name = "feature"
    repo.remote.return_value.url = URL
    repo.git.push.return_value = ""
    return repo


def _run_result(returncode: int = 0, stdout: str = "", stderr: str = "") -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


def _fallback_run(git_result: MagicMock | Exception):
    """subprocess.run stub: the system-git push yields *git_result*."""

    def run(cmd: list[str], **_: object) -> MagicMock:
        if isinstance(git_result, Exception):
            raise git_result
        return git_result

    return run


def test_git_push_returns_token_auth_success_when_github_token_set(
    https_repo: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok1234567890")

    result = git_push(https_repo, set_upstream=True, dry_run=True)

    assert result == (
        "✅ Successfully pushed feature to origin (set upstream tracking)"
        " (dry-run; no remote state modified)"
        "\n🔐 Authenticated via per-call credential helper"
        " (GITHUB_TOKEN environment variable)"
    )
    push = https_repo.git.push
    assert push.call_args.args == ("--set-upstream", "origin", "feature", "--dry-run")
    env = push.call_args.kwargs["env"]
    assert set(env) == {ENV_SOCKET, ENV_NONCE}
    assert "tok1234567890" not in "".join(env.values())
    https_repo.remote.return_value.set_url.assert_not_called()


def test_git_push_returns_outer_auth_error_without_token_text_when_token_push_fails(
    https_repo: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok1234567890")
    https_repo.git.push.side_effect = GitCommandError(
        "push", 1, stderr="Authentication failed"
    )

    result = git_push(https_repo)

    assert result == (
        "❌ Authentication failed. Configure GITHUB_TOKEN environment variable "
        "or GitHub CLI authentication (gh auth login)\n"
        "🔍 Outer GitPython error: Authentication failed"
    )
    https_repo.remote.return_value.set_url.assert_not_called()


def test_git_push_returns_exit_code_failure_when_ssh_github_push_reports_401(
    https_repo: MagicMock,
) -> None:
    https_repo.remote.return_value.url = "git@github.com:owner/repo.git"
    https_repo.git.push.side_effect = GitCommandError("push", 1, stderr="HTTP 401")

    result = git_push(https_repo)

    assert result == "❌ Push failed (exit 1): HTTP 401"


def test_git_push_returns_permission_denied_when_error_mentions_403(
    https_repo: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok1234567890")
    https_repo.git.push.side_effect = GitCommandError("push", 1, stderr="error 403")

    result = git_push(https_repo)

    assert result == "❌ Permission denied. Check repository access permissions"


def test_git_push_returns_rejected_hint_when_token_push_non_fast_forward(
    https_repo: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok1234567890")
    https_repo.git.push.side_effect = GitCommandError(
        "push", 1, stderr="! [rejected] (non-fast-forward)"
    )

    result = git_push(https_repo, force_with_lease=True)

    assert result.startswith(
        "❌ Push rejected (non-fast-forward) even though force_with_lease=True. "
    )


def test_git_push_returns_exit_code_failure_when_token_push_fails_otherwise(
    https_repo: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok1234567890")
    https_repo.git.push.side_effect = GitCommandError("push", 7, stderr="boom")

    result = git_push(https_repo)

    assert result == "❌ Push failed (exit 7): boom"


def test_git_push_returns_push_error_when_unexpected_exception_raised(
    https_repo: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok1234567890")
    https_repo.git.push.side_effect = RuntimeError("kaboom")

    result = git_push(https_repo)

    assert result == "❌ Push error: kaboom"


def test_git_push_returns_system_git_success_when_no_token_available(
    https_repo: MagicMock,
) -> None:
    with patch("subprocess.run", side_effect=_fallback_run(_run_result())) as run:
        result = git_push(https_repo, set_upstream=True, dry_run=True)

    assert result == (
        "✅ Successfully pushed feature to origin (set upstream tracking)"
        " (dry-run; no remote state modified)\n🔐 Used system git authentication"
    )
    assert run.call_args.args[0] == [
        git_executable(),  # absolute, never a PATH lookup (#388)
        "push",
        "--set-upstream",
        "origin",
        "feature",
        "--dry-run",
    ]
    https_repo.git.push.assert_not_called()


def test_git_push_returns_auth_failure_debug_when_system_git_reports_401(
    https_repo: MagicMock,
) -> None:
    failed = _run_result(returncode=1, stderr="fatal: Authentication failed\n")

    with patch("subprocess.run", side_effect=_fallback_run(failed)):
        result = git_push(https_repo)

    assert result == (
        "❌ Authentication failed. Configure GITHUB_TOKEN environment variable "
        "or GitHub CLI authentication (gh auth login)\n"
        "🔍 System git error: fatal: Authentication failed"
    )


def test_git_push_returns_permission_denied_when_system_git_reports_denied(
    https_repo: MagicMock,
) -> None:
    failed = _run_result(returncode=1, stderr="Permission denied")

    with patch("subprocess.run", side_effect=_fallback_run(failed)):
        result = git_push(https_repo)

    assert result == "❌ Permission denied. Check repository access permissions"


def test_git_push_returns_rejected_hint_when_system_git_non_fast_forward(
    https_repo: MagicMock,
) -> None:
    failed = _run_result(returncode=1, stderr="rejected non-fast-forward")

    with patch("subprocess.run", side_effect=_fallback_run(failed)):
        result = git_push(https_repo, force=True)

    assert result.startswith(
        "❌ Push rejected (non-fast-forward) even though force=True. "
    )


def test_git_push_returns_failure_text_when_system_git_fails_otherwise(
    https_repo: MagicMock,
) -> None:
    failed = _run_result(returncode=1, stderr="  something broke \n")

    with patch("subprocess.run", side_effect=_fallback_run(failed)):
        result = git_push(https_repo)

    assert result == "❌ Push failed: something broke"


def test_git_push_returns_timeout_message_when_system_git_times_out(
    https_repo: MagicMock,
) -> None:
    timeout = subprocess.TimeoutExpired("git", 300)

    with patch("subprocess.run", side_effect=_fallback_run(timeout)):
        result = git_push(https_repo)

    assert result == (
        "❌ Push operation timed out. Check network connection and repository access"
    )


def test_git_push_returns_system_git_error_when_subprocess_raises(
    https_repo: MagicMock,
) -> None:
    with patch("subprocess.run", side_effect=_fallback_run(OSError("no git"))):
        result = git_push(https_repo)

    assert result == "❌ System git push failed: no git"
