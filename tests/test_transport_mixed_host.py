"""Non-strict mixed-host refusal under a credential grant (#372 item 3)."""

from pathlib import Path

import git
import pytest

from mcp_server_git.git._transport_auth import (
    push_transport_auth,
    remote_transport_auth,
    submodule_transport_auth,
)
from mcp_server_git.identity.refusal import MIXED_HOST_REFUSED, IdentityRefused

TOKEN = "ghp_" + "b" * 36
SUPER_URL = "https://github.com/acme/super.git"
GITLAB_URL = "https://gitlab.example.com/acme/lib.git"


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


def _map_acme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / "bot.env"
    env_file.write_text(f"GITHUB_TOKEN={TOKEN}\n")
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        "[policy]\nstrict = false\n"
        f'[identities.bot]\nenv_file = "{env_file}"\nowners = ["acme"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def _super_repo(tmp_path: Path, *urls: str, origin: str = SUPER_URL) -> git.Repo:
    repo = git.Repo.init(tmp_path / "super", initial_branch="main")
    repo.create_remote("origin", origin)
    modules = "".join(
        f'[submodule "m{i}"]\n\tpath = m{i}\n\turl = {u}\n' for i, u in enumerate(urls)
    )
    (tmp_path / "super" / ".gitmodules").write_text(modules)
    return repo


def test_submodule_auth_refuses_naming_host_when_gitlab_https_beside_github(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch)
    repo = _super_repo(tmp_path, "https://github.com/acme/lib.git", GITLAB_URL)

    with pytest.raises(IdentityRefused) as exc:
        submodule_transport_auth(repo)

    assert exc.value.code == MIXED_HOST_REFUSED
    assert "gitlab.example.com" in str(exc.value)


def test_submodule_auth_strips_userinfo_when_refusing_mixed_host(tmp_path, monkeypatch):
    _map_acme(tmp_path, monkeypatch)
    secret_url = "https://deploy:s3cr3tpw@gitlab.example.com/acme/lib.git"
    repo = _super_repo(tmp_path, "https://github.com/acme/lib.git", secret_url)

    with pytest.raises(IdentityRefused) as exc:
        submodule_transport_auth(repo)

    text = str(exc.value)
    assert "gitlab.example.com" in text
    assert "s3cr3tpw" not in text
    assert "deploy" not in text


def test_submodule_auth_grants_when_only_github_https_present(tmp_path, monkeypatch):
    _map_acme(tmp_path, monkeypatch)
    repo = _super_repo(tmp_path, "https://github.com/acme/lib.git")

    auth = submodule_transport_auth(repo)

    assert auth is not None
    assert auth.targets == ("acme/lib",)


def test_submodule_auth_returns_none_when_only_gitlab_https_and_no_grant(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch)
    repo = _super_repo(tmp_path, GITLAB_URL, origin=GITLAB_URL)

    assert submodule_transport_auth(repo) is None


def test_submodule_auth_grants_when_ssh_non_github_beside_github_https(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch)
    repo = _super_repo(
        tmp_path,
        "https://github.com/acme/lib.git",
        "git@gitlab.example.com:acme/lib.git",
    )

    auth = submodule_transport_auth(repo)

    assert auth is not None
    assert auth.targets == ("acme/lib",)


def test_push_auth_refuses_when_push_urls_mix_github_and_gitlab_https(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch)
    repo = _super_repo(tmp_path)
    repo.git.remote("set-url", "--push", "origin", SUPER_URL)
    repo.git.remote("set-url", "--add", "--push", "origin", GITLAB_URL)

    with pytest.raises(IdentityRefused) as exc:
        push_transport_auth(repo, "origin", SUPER_URL)

    assert exc.value.code == MIXED_HOST_REFUSED
    assert "gitlab.example.com" in str(exc.value)


def test_remote_auth_refuses_when_remote_has_github_and_gitlab_https_urls(
    tmp_path, monkeypatch
):
    _map_acme(tmp_path, monkeypatch)
    repo = _super_repo(tmp_path)
    repo.git.remote("set-url", "--add", "origin", GITLAB_URL)

    with pytest.raises(IdentityRefused) as exc:
        remote_transport_auth(repo, "origin")

    assert exc.value.code == MIXED_HOST_REFUSED
    assert "gitlab.example.com" in str(exc.value)
