"""Push fallbacks that run without a credential grant are refused when an
identity applies or strict mode is on (#362); non-strict unmapped repos keep
the system-git path."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_server_git.git import _push_ops
from mcp_server_git.git.operations import git_push
from mcp_server_git.identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused

URL = "https://github.com/acme/widget.git"
SSH_URL = "git@example.com:acme/widget.git"
TOKEN = "ghp_" + "n" * 36


def _identities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, strict: bool, mapped: bool
) -> None:
    text = f"[policy]\nstrict = {str(strict).lower()}\n"
    if mapped:
        env_file = tmp_path / "bot.env"
        env_file.write_text(f"GITHUB_TOKEN={TOKEN}\n")
        text += f'[identities.bot]\nenv_file = "{env_file}"\nowners = ["acme"]\n'
    cfg = tmp_path / "identities.toml"
    cfg.write_text(text)
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


def _repo(tmp_path: Path, url: str) -> MagicMock:
    repo = MagicMock()
    repo.working_dir = str(tmp_path)
    repo.active_branch.name = "topic"
    repo.remote.return_value.url = url
    repo.git.push.return_value = ""
    return repo


def test_push_with_system_git_raises_unavailable_when_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identities(tmp_path, monkeypatch, strict=True, mapped=False)

    with patch("subprocess.run") as run:
        with pytest.raises(IdentityRefused) as refused:
            _push_ops._push_with_system_git(
                _repo(tmp_path, URL), URL, ["origin", "main"], "ok", False, False
            )

    assert refused.value.code == IDENTITY_UNAVAILABLE
    run.assert_not_called()


def test_push_with_system_git_raises_unavailable_when_identity_maps_non_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identities(tmp_path, monkeypatch, strict=False, mapped=True)

    with patch("subprocess.run") as run:
        with pytest.raises(IdentityRefused) as refused:
            _push_ops._push_with_system_git(
                _repo(tmp_path, URL), URL, ["origin", "main"], "ok", False, False
            )

    assert refused.value.code == IDENTITY_UNAVAILABLE
    run.assert_not_called()


def test_push_regular_raises_unavailable_when_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identities(tmp_path, monkeypatch, strict=True, mapped=False)
    repo = _repo(tmp_path, SSH_URL)

    with pytest.raises(IdentityRefused) as refused:
        _push_ops._push_regular(repo, SSH_URL, ["origin", "main"], "ok", False, False)

    assert refused.value.code == IDENTITY_UNAVAILABLE
    repo.git.push.assert_not_called()


def test_git_push_returns_unavailable_failure_when_strict_and_auth_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identities(tmp_path, monkeypatch, strict=True, mapped=False)
    repo = _repo(tmp_path, URL)

    with (
        patch.object(_push_ops, "push_transport_auth", return_value=None),
        patch("subprocess.run") as run,
    ):
        result = git_push(repo)

    assert IDENTITY_UNAVAILABLE in result
    assert "credential helper" in result
    run.assert_not_called()
    repo.git.push.assert_not_called()


def test_git_push_returns_system_git_success_when_non_strict_and_unmapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identities(tmp_path, monkeypatch, strict=False, mapped=False)
    ok = MagicMock(returncode=0, stdout="", stderr="")

    with patch("subprocess.run", return_value=ok) as run:
        result = git_push(_repo(tmp_path, URL))

    assert result.endswith("🔐 Used system git authentication")
    run.assert_called_once()
