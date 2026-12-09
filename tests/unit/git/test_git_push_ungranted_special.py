"""Delete/refspec pushes and mapped SSH remotes never run without a grant (#362)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_server_git.git import _push_ops
from mcp_server_git.git.operations import git_push
from mcp_server_git.identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused

URL = "https://github.com/acme/widget.git"
SSH_URL = "git@github.com:acme/widget.git"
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
    repo.remote.return_value.url = url
    repo.git.push.return_value = ""
    return repo


def test_push_regular_raises_unavailable_when_ssh_url_maps_to_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identities(tmp_path, monkeypatch, strict=False, mapped=True)
    repo = _repo(tmp_path, SSH_URL)

    with pytest.raises(IdentityRefused) as refused:
        _push_ops._push_regular(repo, SSH_URL, ["origin", "main"], "ok", False, False)

    assert refused.value.code == IDENTITY_UNAVAILABLE
    repo.git.push.assert_not_called()


@pytest.mark.parametrize(
    "kwargs", [{"delete": True, "branch": "old"}, {"refspec": "a:b"}]
)
def test_git_push_returns_unavailable_failure_when_delete_or_refspec_lacks_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, object]
) -> None:
    _identities(tmp_path, monkeypatch, strict=True, mapped=False)
    repo = _repo(tmp_path, URL)

    with (
        patch.object(_push_ops, "push_transport_auth", return_value=None),
        patch("subprocess.run") as run,
    ):
        result = git_push(repo, **kwargs)  # type: ignore[arg-type]

    assert IDENTITY_UNAVAILABLE in result
    run.assert_not_called()
    repo.git.push.assert_not_called()
