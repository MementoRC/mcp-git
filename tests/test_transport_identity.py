"""Identity resolution for network git calls through the credential helper (#362).

Real repos and ``.gitmodules`` in ``tmp_path``. App identities mint tokens from
the local fake GitHub API of the PR 3 tests; a real ``git credential fill``
proves the helper path serves them.
"""

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import git
import pytest

from mcp_server_git.git._git_env import git_env
from mcp_server_git.git._push_auth import resolve_push_auth
from mcp_server_git.git._remote_ops import git_fetch
from mcp_server_git.git._submodule_urls import resolve_submodule_url
from mcp_server_git.git._transport_auth import submodule_transport_auth
from mcp_server_git.git.operations import git_push
from mcp_server_git.identity.credential_server import credential_grant
from mcp_server_git.identity.credential_wire import ENV_NONCE, ENV_SOCKET
from mcp_server_git.identity.refusal import (
    IDENTITY_UNAVAILABLE,
    NO_AGENT_IDENTITY,
    IdentityRefused,
)
from tests.test_identity_app_tokens import github, rsa_key  # noqa: F401

BOT_TOKEN = "ghp_" + "b" * 36
OTHER_TOKEN = "ghp_" + "c" * 36
SUPER_URL = "https://github.com/acme/super.git"


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


def _identities(tmp_path: Path, monkeypatch, *, strict: bool, owners: dict) -> None:
    """``owners`` maps identity name -> (owner, token)."""
    text = f"[policy]\nstrict = {str(strict).lower()}\n"
    for name, (owner, token) in owners.items():
        env_file = tmp_path / f"{name}.env"
        env_file.write_text(f"GITHUB_TOKEN={token}\n")
        text += f'[identities.{name}]\nenv_file = "{env_file}"\nowners = ["{owner}"]\n'
    cfg = tmp_path / "identities.toml"
    cfg.write_text(text)
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def _super_repo(tmp_path: Path, modules: str, url: str = SUPER_URL) -> git.Repo:
    repo = git.Repo.init(tmp_path / "super", initial_branch="main")
    repo.create_remote("origin", url)
    (tmp_path / "super" / ".gitmodules").write_text(modules)
    return repo


def _module(name: str, url: str) -> str:
    return f'[submodule "{name}"]\n\tpath = {name}\n\turl = {url}\n'


@pytest.mark.parametrize(
    ("url", "base", "expected"),
    [
        ("../lib.git", SUPER_URL, "https://github.com/acme/lib.git"),
        ("./lib.git", SUPER_URL, f"{SUPER_URL}/lib.git"),
        ("../../o/lib.git", SUPER_URL, "https://github.com/o/lib.git"),
        ("https://github.com/x/y.git", SUPER_URL, "https://github.com/x/y.git"),
    ],
)
def test_resolve_submodule_url_returns_absolute_url_when_relative_to_remote(
    url, base, expected
):
    assert resolve_submodule_url(url, base) == expected


def test_submodule_auth_binds_resolved_owner_when_url_is_relative(
    tmp_path, monkeypatch
):
    _identities(tmp_path, monkeypatch, strict=True, owners={"bot": ("acme", BOT_TOKEN)})
    repo = _super_repo(tmp_path, _module("lib", "../lib.git"))

    auth = submodule_transport_auth(repo)

    assert auth is not None
    assert (auth.source, auth.targets) == ("identity:bot", ("acme/lib",))


def test_submodule_auth_refuses_when_relative_url_resolves_to_unmapped_owner_in_strict(
    tmp_path, monkeypatch
):
    _identities(tmp_path, monkeypatch, strict=True, owners={"bot": ("acme", BOT_TOKEN)})
    repo = _super_repo(
        tmp_path, _module("lib", "../lib.git"), "https://github.com/stranger/super.git"
    )

    with pytest.raises(IdentityRefused) as exc:
        submodule_transport_auth(repo)

    assert exc.value.code == NO_AGENT_IDENTITY
    assert exc.value.target == "stranger/lib"


def test_submodule_auth_scans_nested_submodules_when_checked_out(tmp_path, monkeypatch):
    _identities(tmp_path, monkeypatch, strict=True, owners={"bot": ("acme", BOT_TOKEN)})
    repo = _super_repo(tmp_path, _module("lib", "../lib.git"))
    nested = git.Repo.init(tmp_path / "super" / "lib")
    (Path(nested.working_dir) / ".gitmodules").write_text(
        _module("deep", "../deep.git")
    )

    auth = submodule_transport_auth(repo)

    assert auth is not None
    assert auth.targets == ("acme/lib", "acme/deep")


def test_submodule_auth_refuses_when_nested_submodule_has_unmapped_owner_in_strict(
    tmp_path, monkeypatch
):
    _identities(tmp_path, monkeypatch, strict=True, owners={"bot": ("acme", BOT_TOKEN)})
    repo = _super_repo(tmp_path, _module("lib", "../lib.git"))
    nested = git.Repo.init(tmp_path / "super" / "lib")
    (Path(nested.working_dir) / ".gitmodules").write_text(
        _module("deep", "https://github.com/stranger/deep.git")
    )

    with pytest.raises(IdentityRefused) as exc:
        submodule_transport_auth(repo)

    assert exc.value.code == NO_AGENT_IDENTITY


def test_submodule_auth_refuses_when_submodules_map_to_different_identities(
    tmp_path, monkeypatch
):
    owners = {"bot": ("acme", BOT_TOKEN), "other": ("rival", OTHER_TOKEN)}
    _identities(tmp_path, monkeypatch, strict=True, owners=owners)
    modules = _module("a", "../a.git") + _module("b", "https://github.com/rival/b.git")
    repo = _super_repo(tmp_path, modules)

    with pytest.raises(IdentityRefused) as exc:
        submodule_transport_auth(repo)

    assert exc.value.code == IDENTITY_UNAVAILABLE
    assert "different identities" in str(exc.value)


_BOTH = ("acme/a", "acme/b")


@pytest.mark.parametrize(
    ("selectors", "expected"),
    [
        (["a"], ("acme/a",)),
        (["./a"], ("acme/a",)),
        (["a/"], ("acme/a",)),
        (["./a/"], ("acme/a",)),
        (["a", "b"], _BOTH),
        (["a/inner"], ()),
        (["*"], _BOTH),
        (["a*"], _BOTH),
        (["a?"], _BOTH),
        (["[a]"], _BOTH),
        (["a\\"], _BOTH),
        (["."], _BOTH),
        (["./"], _BOTH),
        ([""], _BOTH),
        (["a", ""], _BOTH),
        ([":(glob)a"], _BOTH),
        ([":/a"], _BOTH),
        (["../a"], _BOTH),
        (["a/../b"], _BOTH),
        (["/abs/a"], _BOTH),
        (["--recursive"], _BOTH),
        (["-q"], _BOTH),
        (["a/./b"], _BOTH),
        (["a//b"], _BOTH),
    ],
)
def test_submodule_auth_checks_expected_urls_when_selectors_given(
    tmp_path, monkeypatch, selectors, expected
):
    _identities(tmp_path, monkeypatch, strict=True, owners={"bot": ("acme", BOT_TOKEN)})
    modules = _module("a", "../a.git") + _module("b", "../b.git")
    repo = _super_repo(tmp_path, modules)

    auth = submodule_transport_auth(repo, selectors)

    assert (auth.targets if auth else ()) == expected


def test_submodule_auth_refuses_when_glob_selector_reaches_unmapped_owner_in_strict(
    tmp_path, monkeypatch
):
    _identities(tmp_path, monkeypatch, strict=True, owners={"bot": ("acme", BOT_TOKEN)})
    modules = _module("a", "../a.git") + _module(
        "b", "https://github.com/stranger/b.git"
    )
    repo = _super_repo(tmp_path, modules)

    with pytest.raises(IdentityRefused) as exc:
        submodule_transport_auth(repo, ["a*"])

    assert exc.value.target == "stranger/b"


def _stub_git(tmp_path: Path, monkeypatch) -> Path:
    """A ``git`` that dumps its argv and env for network subcommands, then exits."""
    dump = tmp_path / "child.dump"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "git"
    body = (
        f'for a in "$@"; do case "$a" in fetch|push) {{ echo "ARGV $*"; env; }}'
        f' > "{dump}"; exit 0;; esac; done\n'
    )
    stub.write_text(f'#!/bin/sh\n{body}exec "{shutil.which("git")}" "$@"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return dump


def test_git_child_never_sees_token_when_fetch_uses_identity(tmp_path, monkeypatch):
    _identities(
        tmp_path, monkeypatch, strict=False, owners={"bot": ("acme", BOT_TOKEN)}
    )
    repo = git.Repo.init(tmp_path / "work", initial_branch="main")
    repo.create_remote("origin", SUPER_URL)
    dump = _stub_git(tmp_path, monkeypatch)

    result = git_fetch(repo)

    text = dump.read_text()
    assert result.startswith("✅"), result
    assert BOT_TOKEN not in text
    assert f"{ENV_SOCKET}=" in text and f"{ENV_NONCE}=" in text
    assert "credential.helper" in text  # GIT_CONFIG_KEY_n names the helper


async def test_helper_serves_app_installation_token_when_identity_is_an_app(
    tmp_path,
    monkeypatch,
    rsa_key,  # noqa: F811
    github,  # noqa: F811
):
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        f'[identities.app-bot]\napp_id = 4242\nprivate_key_file = "{rsa_key[0]}"\n'
        'installation_id = 7001\nrepos = ["acme/repo"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    auth = resolve_push_auth(None, "https://github.com/acme/repo.git")  # type: ignore[arg-type]
    assert auth is not None

    def fill() -> subprocess.CompletedProcess:
        with credential_grant(auth.credential_identity, auth.targets) as grant:
            return subprocess.run(
                ["git", "credential", "fill"],
                input="protocol=https\nhost=github.com\npath=acme/repo.git\n\n",
                capture_output=True,
                text=True,
                env=git_env(["git", "push"], extra=grant),
                cwd=tmp_path,
                timeout=60,
                check=False,
            )

    # The fake GitHub API runs on this loop: the blocking git call goes to a thread.
    result = await asyncio.to_thread(fill)

    assert result.returncode == 0, result.stderr
    assert "username=x-access-token\n" in result.stdout
    assert "password=ghs_01" in result.stdout
    assert github.mints == 1


async def test_git_push_reports_app_identity_when_push_url_is_rewritten_locally(
    tmp_path,
    monkeypatch,
    rsa_key,  # noqa: F811
    github,  # noqa: F811
):
    """Grant plumbing only: a local ``insteadOf`` target never asks for credentials.

    The helper serving an App token is proven by the ``git credential fill`` test
    above; this one proves a push carrying an App grant still completes.
    """
    cfg = tmp_path / "identities.toml"
    cfg.write_text(
        f'[identities.app-bot]\napp_id = 4242\nprivate_key_file = "{rsa_key[0]}"\n'
        'installation_id = 7001\nrepos = ["acme/repo"]\n'
    )
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    bare = tmp_path / "remote.git"
    git.Repo.init(bare, bare=True)
    repo = git.Repo.init(tmp_path / "work", initial_branch="topic")
    with repo.config_writer() as writer:
        writer.set_value("user", "name", "T")
        writer.set_value("user", "email", "t@example.com")
        writer.set_value(
            f'url "{bare}"', "insteadOf", "https://github.com/acme/repo.git"
        )
    (tmp_path / "work" / "a.txt").write_text("a")
    repo.index.add(["a.txt"])
    repo.index.commit("a")
    repo.create_remote("origin", "https://github.com/acme/repo.git")

    result = git_push(repo)

    assert result.startswith("✅"), result
    assert "identity: app-bot" in result
    assert [h.name for h in git.Repo(bare).heads] == ["topic"]
