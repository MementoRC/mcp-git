"""The single git env wrapper and strict-mode transport gate (#362, PR 1b part 1).

Real repositories in ``tmp_path`` and a ``git`` stub on ``PATH`` that dumps the
child environment; no network is ever reached.
"""

import os
import shutil
import subprocess
from pathlib import Path

import git
import pytest

from mcp_server_git.git._git_env import git_env, git_subcommand
from mcp_server_git.git._remote_ops import git_clone, git_fetch, git_pull
from mcp_server_git.git._remote_url import (
    RemoteKind,
    classify_remote_url,
    effective_remote_url,
)
from mcp_server_git.git._submodule_ops import git_submodule_add, git_submodule_update
from mcp_server_git.git.operations import git_push
from mcp_server_git.identity.broker import strict_refusal
from mcp_server_git.identity.credential_server import credential_grant
from mcp_server_git.identity.credential_wire import ENV_NONCE, ENV_SOCKET, HELPER_MODULE
from mcp_server_git.identity.env_policy import CHILD_STRIP
from mcp_server_git.utils.tool_failure import ToolFailure

BOT_TOKEN = "ghp_" + "b" * 36
OWNER_TOKEN = "ghp_" + "o" * 36
SECRET_VARS = (*CHILD_STRIP, "SSH_AUTH_SOCK")
GITHUB_URL = "https://github.com/acme/widget.git"
SCP_URL = "git@github.com:acme/widget.git"
PLANTED_GIT_CONFIG = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "core.hooksPath",
    "GIT_CONFIG_VALUE_0": "/evil",
    "GIT_CONFIG_PARAMETERS": "'core.hooksPath=/evil'",
}


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Empty global git config, no system config, no ambient identity or SSH."""
    home = tmp_path / "home"
    home.mkdir()
    gitconfig = home / ".gitconfig"
    gitconfig.write_text("")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_SSH_COMMAND", "GITHUB_TOKEN", "GH_TOKEN", *SECRET_VARS):
        monkeypatch.delenv(name, raising=False)
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.com")
    return gitconfig


def _configure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, strict: bool, mapped: bool
) -> None:
    env_file = tmp_path / "bot.env"
    env_file.write_text(f"GITHUB_TOKEN={BOT_TOKEN}\n")
    text = f"[policy]\nstrict = {str(strict).lower()}\n"
    if mapped:
        text += f'[identities.bot]\nenv_file = "{env_file}"\nrepos = ["acme/widget"]\n'
    cfg = tmp_path / "identities.toml"
    cfg.write_text(text)
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def _plant_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*SECRET_VARS, *PLANTED_GIT_CONFIG):
        monkeypatch.setenv(name, PLANTED_GIT_CONFIG.get(name, "secret"))


def _stub_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stop_at_network: bool
) -> Path:
    """A ``git`` on PATH that dumps its env; optionally ends network subcommands.

    Everything else runs the real git, so ``remote get-url`` and friends work.
    """
    real_git = shutil.which("git")
    dump = tmp_path / "env.dump"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "git"
    if stop_at_network:
        body = (
            f'for a in "$@"; do case "$a" in fetch|pull|clone|submodule|push)'
            f' env > "{dump}"; exit 0;; esac; done\n'
        )
    else:
        body = f'env > "{dump}"\n'
    stub.write_text(f'#!/bin/sh\n{body}exec "{real_git}" "$@"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return dump


def _dumped(dump: Path) -> dict[str, str]:
    return dict(
        line.split("=", 1) for line in dump.read_text().splitlines() if "=" in line
    )


def _config_pairs(env: dict[str, str]) -> list[tuple[str, str]]:
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    return [
        (env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(count)
    ]


def _repo(tmp_path: Path, url: str) -> git.Repo:
    repo = git.Repo.init(tmp_path / "work", initial_branch="main")
    repo.create_remote("origin", url)
    return repo


def _ssh_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """GIT_SSH_COMMAND that records that ssh was reached, then fails."""
    marker = tmp_path / "ssh.reached"
    script = tmp_path / "fake-ssh"
    script.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
    script.chmod(0o755)
    monkeypatch.setenv("GIT_SSH_COMMAND", str(script))
    return marker


def _planted_helper(isolated_env: Path, tmp_path: Path) -> Path:
    marker = tmp_path / "helper.ran"
    script = tmp_path / "owner-helper"
    script.write_text(
        f'#!/bin/sh\ntouch "{marker}"\necho username=planted\n'
        "echo password=owner-secret\n"
    )
    script.chmod(0o755)
    isolated_env.write_text(f"[credential]\n\thelper = !{script}\n")
    return marker


def _credential_fill(env: dict[str, str], host: str, cwd: Path):
    return subprocess.run(
        ["git", "credential", "fill"],
        input=f"protocol=https\nhost={host}\npath=acme/widget.git\n\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        check=False,
    )


# --- GitPython children get a full, stripped env -----------------------------


def test_gitpython_child_lacks_stripped_vars_when_strict(
    tmp_path, monkeypatch, isolated_env
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)
    repo = _repo(tmp_path, GITHUB_URL)
    _plant_secrets(monkeypatch)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=False)

    repo.git.status()

    env = _dumped(dump)
    assert "PATH" in env
    for name in (*SECRET_VARS, *PLANTED_GIT_CONFIG):
        assert name not in env


def test_gitpython_child_keeps_only_ssh_auth_sock_for_commit_when_strict(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)
    repo = _repo(tmp_path, GITHUB_URL)
    with repo.config_writer() as writer:
        writer.set_value("gpg", "format", "ssh")
    _plant_secrets(monkeypatch)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=False)

    repo.git.commit("--allow-empty", "-m", "x")

    env = _dumped(dump)
    assert "SSH_AUTH_SOCK" in env
    for name in (*CHILD_STRIP, *PLANTED_GIT_CONFIG):
        assert name not in env


def test_gitpython_child_inherits_everything_when_non_strict(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, strict=False, mapped=False)
    repo = _repo(tmp_path, GITHUB_URL)
    _plant_secrets(monkeypatch)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=False)

    repo.git.status()

    assert {*SECRET_VARS, "GIT_CONFIG_COUNT"} <= set(_dumped(dump))


def test_clone_child_lacks_stripped_vars_when_strict(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)
    bare = tmp_path / "remote.git"
    git.Repo.init(bare, bare=True)
    _plant_secrets(monkeypatch)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=False)

    result = git_clone(str(bare), str(tmp_path / "copy"))

    assert result.startswith("✅"), result
    env = _dumped(dump)
    for name in SECRET_VARS:
        assert name not in env
    # the planted GIT_CONFIG_* are gone; only the wrapper's own entries remain
    assert "GIT_CONFIG_PARAMETERS" not in env
    assert "/evil" not in dump.read_text()
    assert ("core.hooksPath", "/evil") not in _config_pairs(env)


def test_git_env_returns_full_env_not_merged_over_os_environ_when_called(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)
    _plant_secrets(monkeypatch)

    merged = {**os.environ, "GIT_EDITOR": "true"}
    env = git_env(["git", "status"], merged)

    assert env["GIT_EDITOR"] == "true"
    assert not set(SECRET_VARS) & set(env)


def test_git_subcommand_skips_global_options_when_parsing_argv():
    argv = ["git", "-c", "a=b", "-C", "/x", "--no-pager", "fetch", "origin"]
    assert git_subcommand(argv) == "fetch"
    assert git_subcommand(["git"]) is None
    assert git_subcommand("git fetch") is None


# --- credential helpers -------------------------------------------------------


def test_git_env_blocks_planted_global_helper_when_strict(
    tmp_path, monkeypatch, isolated_env
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)
    marker = _planted_helper(isolated_env, tmp_path)

    result = _credential_fill(git_env(["git", "fetch"]), "github.com", tmp_path)

    assert result.returncode != 0
    assert "owner-secret" not in result.stdout
    assert not marker.exists()


def test_git_env_runs_planted_helper_when_non_strict_and_no_identity_token(
    tmp_path, monkeypatch, isolated_env
):
    _configure(tmp_path, monkeypatch, strict=False, mapped=False)
    marker = _planted_helper(isolated_env, tmp_path)

    result = _credential_fill(git_env(["git", "fetch"]), "github.com", tmp_path)

    assert "password=owner-secret" in result.stdout
    assert marker.exists()


def test_git_env_serves_token_to_github_only_when_grant_in_env(
    tmp_path, monkeypatch, isolated_env
):
    _configure(tmp_path, monkeypatch, strict=False, mapped=True)
    marker = _planted_helper(isolated_env, tmp_path)

    with credential_grant("bot", ("acme/widget",)) as grant:
        env = git_env(["git", "fetch"], extra=grant)
        github = _credential_fill(env, "github.com", tmp_path)
        other = _credential_fill(env, "gitlab.example.com", tmp_path)

    assert f"password={BOT_TOKEN}" in github.stdout
    assert BOT_TOKEN not in other.stdout
    assert other.returncode != 0
    assert not marker.exists()


def test_git_env_sets_no_prompt_and_ssh_refusal_only_for_strict_network_calls(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)

    network = git_env(["git", "fetch"])
    local = git_env(["git", "status"])

    assert network["GIT_TERMINAL_PROMPT"] == "0"
    assert "SSH transport is disabled" in network["GIT_SSH_COMMAND"]
    assert ("protocol.ssh.allow", "never") in _config_pairs(network)
    assert ("credential.helper", "") in _config_pairs(network)
    assert "GIT_SSH_COMMAND" not in local
    assert "GIT_CONFIG_COUNT" not in local


def test_git_env_leaves_ssh_and_helpers_alone_when_non_strict_network_call(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=False, mapped=False)
    monkeypatch.setenv("GIT_SSH_COMMAND", "my-ssh")

    env = git_env(["git", "fetch"])

    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_SSH_COMMAND"] == "my-ssh"
    assert _config_pairs(env) == []


# --- strict transport gate ----------------------------------------------------

REFUSED_URLS = [
    SCP_URL,
    "ssh://git@github.com/acme/widget.git",
    "https://gitlab.example.com/acme/widget.git",
    "git://github.com/acme/widget.git",
]


def _fetch(repo, url, tmp_path):
    return git_fetch(repo)


def _pull(repo, url, tmp_path):
    return git_pull(repo, branch="main")


def _push(repo, url, tmp_path):
    return git_push(repo, branch="topic")


def _clone(repo, url, tmp_path):
    return git_clone(url, str(tmp_path / "copy"))


def _submodule_add(repo, url, tmp_path):
    return git_submodule_add(repo, url, "vendor/dep")


NETWORK_OPS = [_fetch, _pull, _push, _clone, _submodule_add]


@pytest.mark.parametrize("op", NETWORK_OPS, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.parametrize("url", REFUSED_URLS)
def test_network_op_refuses_with_no_agent_identity_when_strict_and_remote_not_https_github(
    tmp_path, monkeypatch, url, op
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=True)
    marker = _ssh_marker(tmp_path, monkeypatch)
    repo = _repo(tmp_path, url)

    result = op(repo, url, tmp_path)

    assert isinstance(result, ToolFailure)
    assert "NO_AGENT_IDENTITY" in result
    assert "HTTPS" in result
    assert not marker.exists()


def test_fetch_refuses_when_strict_and_insteadof_rewrites_https_to_ssh(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=True)
    marker = _ssh_marker(tmp_path, monkeypatch)
    repo = _repo(tmp_path, GITHUB_URL)
    with repo.config_writer() as cfg:
        cfg.set_value('url "ssh://git@github.com/"', "insteadOf", "https://github.com/")

    result = git_fetch(repo)

    assert "NO_AGENT_IDENTITY" in result
    assert not marker.exists()


def test_fetch_refuses_when_strict_and_https_github_has_no_identity(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=False)
    repo = _repo(tmp_path, GITHUB_URL)

    result = git_fetch(repo)

    assert isinstance(result, ToolFailure)
    assert "NO_AGENT_IDENTITY" in result
    assert str(tmp_path / "identities.toml") in result


def test_submodule_update_refuses_when_strict_and_gitmodules_url_is_ssh(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=True)
    marker = _ssh_marker(tmp_path, monkeypatch)
    repo = _repo(tmp_path, GITHUB_URL)
    (tmp_path / "work" / ".gitmodules").write_text(
        f'[submodule "dep"]\n\tpath = dep\n\turl = {SCP_URL}\n'
    )

    result = git_submodule_update(repo)

    assert "NO_AGENT_IDENTITY" in result
    assert not marker.exists()


def test_gitpython_fetch_never_reaches_ssh_when_strict_and_classifier_bypassed(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=True, mapped=True)
    marker = _ssh_marker(tmp_path, monkeypatch)
    repo = _repo(tmp_path, GITHUB_URL)
    with repo.config_writer() as cfg:
        cfg.set_value("core", "sshCommand", f"touch {marker}; false #")

    with pytest.raises(git.GitCommandError):
        repo.git.fetch(SCP_URL)

    assert not marker.exists()


def test_fetch_reaches_ssh_unchanged_when_non_strict(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch, strict=False, mapped=False)
    marker = _ssh_marker(tmp_path, monkeypatch)
    repo = _repo(tmp_path, SCP_URL)

    result = git_fetch(repo)

    assert "NO_AGENT_IDENTITY" not in result
    assert marker.exists()


# --- identity token on non-push network ops ----------------------------------


@pytest.mark.parametrize("strict", [True, False])
def test_fetch_and_pull_use_identity_token_when_repo_mapped(
    tmp_path, monkeypatch, strict
):
    _configure(tmp_path, monkeypatch, strict=strict, mapped=True)
    repo = _repo(tmp_path, GITHUB_URL)
    monkeypatch.setenv("GITHUB_TOKEN", OWNER_TOKEN)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=True)

    for op in (git_fetch, lambda r: git_pull(r, branch="main")):
        dump.unlink(missing_ok=True)
        assert op(repo).startswith("✅")
        env = _dumped(dump)
        assert {ENV_SOCKET, ENV_NONCE} <= set(env)
        assert ("credential.helper", "") in _config_pairs(env)
        assert any(HELPER_MODULE in value for _, value in _config_pairs(env))
        assert BOT_TOKEN not in dump.read_text()
        assert OWNER_TOKEN not in dump.read_text() or not strict


def test_clone_and_submodule_add_use_identity_grant_when_repo_mapped(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=False, mapped=True)
    repo = _repo(tmp_path, GITHUB_URL)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=True)

    git_clone(GITHUB_URL, str(tmp_path / "copy"))
    assert ENV_NONCE in _dumped(dump)

    dump.unlink()
    result = git_submodule_add(repo, GITHUB_URL, "vendor/dep")
    assert result.startswith("✅")
    assert ENV_NONCE in _dumped(dump)
    assert BOT_TOKEN not in dump.read_text()


def test_fetch_leaves_system_helpers_when_non_strict_and_repo_unmapped(
    tmp_path, monkeypatch
):
    _configure(tmp_path, monkeypatch, strict=False, mapped=False)
    repo = _repo(tmp_path, GITHUB_URL)
    dump = _stub_git(tmp_path, monkeypatch, stop_at_network=True)

    assert git_fetch(repo).startswith("✅")

    env = _dumped(dump)
    assert ENV_NONCE not in env
    assert _config_pairs(env) == []


# --- classifier, effective URL, hint -----------------------------------------


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        (GITHUB_URL, RemoteKind.HTTPS_GITHUB),
        ("https://x-access-token:t@github.com/a/b", RemoteKind.HTTPS_GITHUB),
        ("https://gitlab.com/a/b.git", RemoteKind.HTTPS_OTHER),
        ("http://github.com/a/b.git", RemoteKind.OTHER),
        (SCP_URL, RemoteKind.SSH),
        ("example.com:a/b.git", RemoteKind.SSH),
        ("ssh://git@github.com/a/b.git", RemoteKind.SSH),
        ("git+ssh://git@github.com/a/b.git", RemoteKind.SSH),
        ("file:///srv/repo.git", RemoteKind.FILE),
        ("/srv/repo.git", RemoteKind.FILE),
        ("../sibling.git", RemoteKind.FILE),
        ("git://github.com/a/b.git", RemoteKind.OTHER),
        ("", RemoteKind.OTHER),
    ],
)
def test_classify_remote_url_returns_kind_when_given_url(url, kind):
    assert classify_remote_url(url) is kind


def test_effective_remote_url_applies_insteadof_when_remote_configured(tmp_path):
    repo = _repo(tmp_path, GITHUB_URL)
    with repo.config_writer() as cfg:
        cfg.set_value('url "ssh://git@github.com/"', "insteadOf", "https://github.com/")

    url = effective_remote_url(repo, "origin")

    assert classify_remote_url(url) is RemoteKind.SSH


def test_strict_refusal_hint_names_configured_path_when_env_var_set(
    tmp_path, monkeypatch
):
    cfg = tmp_path / "custom" / "ids.toml"
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))

    refusal = strict_refusal("acme/widget")

    assert str(cfg) in refusal.hint
    assert ".config/mcp-git" not in refusal.hint


def test_strict_refusal_hint_names_default_path_when_env_var_unset(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("MCP_GIT_IDENTITIES", raising=False)

    refusal = strict_refusal("acme/widget")

    assert str(Path("~/.config/mcp-git/identities.toml").expanduser()) in refusal.hint
