"""policy.toml / detected.toml / effective gated set / glob semantics."""

import os
import re
import stat
from pathlib import Path

import pytest

from mcp_server_git.github.pr_actions import github_merge_pr
from mcp_server_git.identity import agent_gate
from mcp_server_git.identity.agent_gate import (
    AgentGatePolicyError,
    detected_path,
    detected_repos,
    effective_gate,
    gate_dir,
    matches_any,
    record_detected,
    reset_detected,
    shared_policy,
)
from mcp_server_git.identity.agent_gate.globs import compile_glob
from mcp_server_git.identity.config import IdentityError
from tests._agent_gate_helpers import protect, write_policy
from tests._fake_github_api import serve_fake_api
from tests.test_gated_repo_merge import (
    ORACLE,
    REPO,
    _assert_refused,
    _config,
    _serve_merge,
)

SRC = Path(agent_gate.__file__).parents[2]


def test_shared_policy_returns_rules_when_policy_is_valid():
    write_policy(
        'version = 1\n[gated]\nrepos = ["Acme/Widget"]\nruleset_names = ["Gate"]\n'
        '[[protected]]\nrepo = "Acme/Widget"\nmode = "flag"\npaths = ["a/**"]\n'
    )
    policy = shared_policy()
    assert policy.gated_repos == {"acme/widget"}
    assert policy.gated_ruleset_names == {"gate"}
    assert [(r.repo, r.mode, r.paths) for r in policy.protected] == [
        ("acme/widget", "flag", ("a/**",))
    ]


def test_shared_policy_returns_empty_when_file_is_missing():
    policy = shared_policy()
    assert not policy.gated_repos and not policy.protected


@pytest.mark.parametrize(
    "text",
    [
        "version = [",
        "",
        "version = 2\n",
        "version = true\n",
        "version = 1\nsurprise = 1\n",
        "version = 1\n[gated]\nrepos = 'acme/widget'\n",
        "version = 1\n[gated]\nrepos = [1]\n",
        "version = 1\n[gated]\nrepos = ['no-slash']\n",
        "version = 1\n[gated]\nextra = []\n",
        "version = 1\n[[protected]]\nrepo = 'a/b'\nmode = 'allow'\npaths = []\n",
        "version = 1\n[[protected]]\nrepo = 'a/b'\nmode = 'deny'\npaths = ['!x']\n",
        "version = 1\n[[protected]]\nrepo = 'a/b'\nmode = 'deny'\nextra = 1\n",
        "version = 1\n[[protected]]\nrepo = 'a/b'\nmode = 'deny'\npaths = 'x'\n",
        "version = 1\nprotected = 3\n",
    ],
)
def test_shared_policy_raises_when_policy_is_invalid(text):
    write_policy(text)
    with pytest.raises(AgentGatePolicyError, match="agent-gate policy unreadable"):
        shared_policy()


def test_shared_policy_reloads_when_file_changes():
    path = write_policy("version = 1\n")
    assert not shared_policy().gated_repos
    path.write_text('version = 1\n[gated]\nrepos = ["a/b"]\n', encoding="utf-8")
    assert shared_policy().gated_repos == {"a/b"}


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("docs/locked/**", "docs/locked/a/b.txt", True),
        ("docs/locked/**", "docs/other/a.txt", False),
        (".github/workflows", ".github/workflows/ci.yml", True),
        ("**/secrets.yml", "secrets.yml", True),
        ("**/secrets.yml", "a/b/secrets.yml", True),
        ("a/**/b.txt", "a/b.txt", True),
        ("a/**/b.txt", "a/x/y/b.txt", True),
        ("*.yml", "ci.yml", True),
        ("*.yml", "dir/ci.yml", False),
        ("docs/*.md", "docs/sub/x.md", False),
        ("file?.txt", "file1.txt", True),
        ("file[0-9].txt", "file7.txt", True),
        ("file[!0-9].txt", "file7.txt", False),
        ("/CODEOWNERS", "CODEOWNERS", True),
        ("docs/", "docs/x/y", True),
    ],
)
def test_matches_any_follows_gitignore_style_globs_when_pattern_given(
    glob, path, expected
):
    assert matches_any((compile_glob(glob),), path) is expected


@pytest.mark.parametrize("glob", ["", "!x", "/"])
def test_compile_glob_raises_when_pattern_is_unsupported(glob):
    with pytest.raises(ValueError):
        compile_glob(glob)


def test_record_detected_writes_private_file_when_dir_is_absent():
    assert not gate_dir().exists()
    record_detected("Acme/Widget")
    assert stat.S_IMODE(detected_path().stat().st_mode) == 0o600
    assert stat.S_IMODE(gate_dir().stat().st_mode) == 0o700
    text = detected_path().read_text()
    assert re.search(r'\[repos\."acme/widget"\]\ndetected_at = "\d{4}-', text)
    names = sorted(p.name for p in gate_dir().iterdir())
    assert names == [".detected.lock", "detected.toml"]


def test_record_detected_tightens_directory_when_it_already_exists_world_open():
    gate_dir().mkdir(parents=True, mode=0o755, exist_ok=True)
    gate_dir().chmod(0o755)
    record_detected("a/one")
    assert stat.S_IMODE(gate_dir().stat().st_mode) == 0o700


def test_record_detected_merges_other_process_entries_when_file_changed_on_disk():
    record_detected("a/one")
    # Another process added a/two after this one last read the file.
    detected_path().write_text(
        'version = 1\n[repos."a/one"]\ndetected_at = "x"\n'
        '[repos."a/two"]\ndetected_at = "y"\n'
    )
    record_detected("a/three")
    reset_detected()
    assert detected_repos() == {"a/one", "a/two", "a/three"}


def test_record_detected_keeps_slug_gated_and_retries_when_write_fails(monkeypatch):
    real_replace = os.replace

    def boom(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    record_detected("a/one")
    assert detected_repos() == {"a/one"}  # never ungated
    assert not detected_path().exists()
    monkeypatch.setattr(os, "replace", real_replace)
    record_detected("a/one")  # known but unsaved: retried
    reset_detected()
    assert detected_repos() == {"a/one"}


def test_record_detected_adds_and_never_removes_entries_when_file_is_edited():
    record_detected("a/one")
    record_detected("a/two")
    detected_path().write_text('version = 1\n[repos."a/two"]\ndetected_at = "x"\n')
    reset_detected()
    assert detected_repos() == {"a/two"}  # fresh process sees only the file
    record_detected("a/three")
    assert detected_repos() == {"a/two", "a/three"}
    assert detected_repos() >= {"a/two"}


def test_detected_repos_keeps_last_good_set_when_file_is_truncated():
    record_detected("a/one")
    detected_path().write_text('version = 1\n[repos."a/o')  # truncated mid-write
    assert detected_repos() == {"a/one"}
    detected_path().write_text("")
    assert detected_repos() == {"a/one"}
    detected_path().unlink()
    assert detected_repos() == {"a/one"}


def test_record_detected_heals_the_file_when_it_was_truncated():
    record_detected("a/one")
    detected_path().write_text("version = 1\n[repos.")
    record_detected("a/two")
    reset_detected()
    assert detected_repos() == {"a/one", "a/two"}


def test_record_detected_ignores_a_malformed_slug():
    record_detected("not a slug")
    assert not detected_path().exists()


def test_effective_gate_unions_all_sources_when_each_lists_a_repo(
    tmp_path, monkeypatch
):
    _config(
        tmp_path,
        monkeypatch,
        'gated_repos = ["a/ident"]\ngated_ruleset_names = ["from-ident"]\n',
    )
    write_policy(
        'version = 1\n[gated]\nrepos = ["a/shared"]\nruleset_names = ["from-shared"]\n'
    )
    record_detected("a/detected")
    gate = effective_gate()
    assert gate.gated_repos == {"a/ident", "a/shared", "a/detected"}
    assert gate.gated_ruleset_names == {"from-ident", "from-shared"}


def test_effective_gate_raises_when_policy_toml_is_invalid(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    write_policy("version = [")
    with pytest.raises(IdentityError, match="agent-gate policy unreadable"):
        effective_gate()


async def test_github_merge_pr_refuses_when_repo_is_gated_by_policy_toml_only(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    write_policy('version = 1\n[gated]\nrepos = ["Acme/Widget"]\n')
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)


async def test_github_merge_pr_refuses_when_policy_toml_ruleset_name_is_active(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    write_policy('version = 1\n[gated]\nruleset_names = ["Shared-Gate"]\n')
    async with serve_fake_api(monkeypatch) as fake:
        rulesets = [{"name": "shared-gate", "enforcement": "active"}]
        _serve_merge(fake, (200, rulesets))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)


async def test_github_merge_pr_records_detected_repo_when_oracle_ruleset_is_active(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [ORACLE]))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert detected_repos() == {"acme/widget"}
    assert "acme/widget" in detected_path().read_text()


async def test_github_merge_pr_skips_ruleset_lookup_when_repo_was_detected_before(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    record_detected("acme/widget")
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert ("GET", "/repos/acme/widget/rulesets") not in fake.requests


async def test_github_merge_pr_refuses_fail_closed_when_policy_toml_is_invalid(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    write_policy("version = [")
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert "agent-gate policy unreadable" in result


def test_agent_gate_sources_never_write_policy_toml_when_scanned():
    """Convention guard: only detected.py may write, and it never names policy.toml."""
    writers = re.compile(
        r"write_text|write_bytes|os\.replace|os\.rename|mkstemp|open\([^)]*[\"'][wax]"
    )
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "policy_path" in text or "policy.toml" in text:
            if path.name != "detected.py" and writers.search(text):
                offenders.append(path.name)
    assert not offenders
    detected_src = (SRC / "identity" / "agent_gate" / "detected.py").read_text()
    assert "policy_path" not in detected_src


async def test_policy_toml_is_untouched_when_gate_features_run(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    path = protect()
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    record_detected("acme/widget")
    effective_gate()
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [ORACLE]))
        await github_merge_pr(**REPO, pr_number=3)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    names = set(os.listdir(gate_dir()))
    assert names == {"policy.toml", "detected.toml", ".detected.lock"}
