"""Hardening of the oracle-gated merge refusal (board seq 68; review of PR #373)."""

import asyncio
import os
import time
from pathlib import Path

import pytest

from mcp_server_git.github._gh_runner import _run_gh_command
from mcp_server_git.github.cli import gh_merge_pr
from mcp_server_git.github.pr_actions import github_merge_pr
from mcp_server_git.identity import merge_gate
from mcp_server_git.identity.refusal import GATED_REPO_MERGE_REFUSED, IdentityRefused
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._fake_github_api import serve_fake_api
from tests.test_gated_repo_merge import (
    ORACLE,
    REPO,
    RULESETS,
    _assert_refused,
    _config,
    _gh_repo,
    _merge_attempts,
    _serve_merge,
)


def _rewrite(policy: str) -> None:
    cfg = Path(os.environ["MCP_GIT_IDENTITIES"])
    cfg.write_text(f"[policy]\n{policy}")
    os.utime(cfg, ns=(time.time_ns(), time.time_ns() + 10_000_000_000))


async def test_github_merge_pr_refuses_when_policy_adds_ruleset_name_after_cached_lookup(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [{"name": "Other-Gate", "enforcement": "active"}]))
        assert await github_merge_pr(**REPO, pr_number=3) == (
            "✅ Pull Request successfully merged"
        )
        _rewrite('gated_ruleset_names = ["other-gate"]\n')
        result = await github_merge_pr(**REPO, pr_number=3)
    assert result.startswith(GATED_REPO_MERGE_REFUSED)
    assert fake.requests.count(("GET", RULESETS)) == 1  # the cache was reused
    assert len(_merge_attempts(fake)) == 1


async def test_github_merge_pr_requests_inherited_rulesets_when_listing(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [ORACLE]))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert fake.queries[RULESETS]["includes_parents"] == "true"


@pytest.mark.parametrize(
    "entries",
    [
        ["not-an-object"],
        [{"enforcement": "active"}],
        [{"name": "oracle-ruleset"}],
        [{"name": 7, "enforcement": "active"}],
        [{"name": "x", "enforcement": None}],
    ],
)
async def test_github_merge_pr_refuses_when_ruleset_entry_is_malformed(
    tmp_path, monkeypatch, entries
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, entries))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert "Could not verify" in result
    assert "acme/widget" not in merge_gate._cache  # a failed lookup is not cached


async def test_auto_detected_keeps_gate_when_older_lookup_finishes_last(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    release = asyncio.Event()
    calls: list[str] = []

    async def lookup(slug, token):
        calls.append(slug)
        if len(calls) == 1:  # the older lookup: saw no gate, finishes last
            await release.wait()
            return frozenset()
        return frozenset({"oracle-ruleset"})

    monkeypatch.setattr(merge_gate, "_active_ruleset_names", lookup)
    older = asyncio.ensure_future(merge_gate._auto_detected("acme/widget", None))
    await asyncio.sleep(0)
    assert calls == ["acme/widget"]  # the older lookup is in flight
    assert await merge_gate._auto_detected("acme/widget", None) is True
    release.set()
    assert await older is True  # merged with the newer result, never ungated
    assert "oracle-ruleset" in merge_gate._cache["acme/widget"][1]


async def test_github_merge_pr_refuses_when_policy_reload_is_invalid(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, 'gated_repos = ["acme/widget"]\n')
    merge_gate._configured("acme/widget")  # pins the startup policy
    _rewrite("gated_repos = 3\n")
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert "unreadable" in result


async def test_github_merge_pr_refuses_when_policy_file_becomes_unparsable(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    merge_gate._configured("acme/widget")  # startup policy has no gated repos
    _rewrite("this is = not valid toml [\n")
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    # The identity broker itself refuses an unparsable map, before the gate runs.
    assert isinstance(result, ToolFailure)
    assert _merge_attempts(fake) == []


async def test_gh_merge_pr_refuses_with_gate_code_when_strict_has_no_identity(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, 'strict = true\ngated_repos = ["acme/widget"]\n')
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    repo, marker = _gh_repo(tmp_path, monkeypatch)
    result = await gh_merge_pr(repo, 7)
    assert result.startswith(GATED_REPO_MERGE_REFUSED)
    assert not marker.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["pr", "merge", "https://github.com/Other/Gated/pull/7", "--squash"],
        ["pr", "merge", "7", "--repo", "other/gated"],
        ["pr", "merge", "7", "-R", "github.com/OTHER/gated"],
        ["pr", "merge", "7", "--repo=other/gated"],
        ["pr", "merge", "7", "-R", "nonsense"],
        ["api", "graphql", "--input", "q.json"],
        ["api", "graphql", "-F", "query=@q.graphql"],
        [
            "api",
            "graphql",
            "-f",
            "query=mutation { mergePullRequest, (input: {}) { x } }",
        ],
        ["api", "-X", "PUT", "repos/other/gated/pulls/7/merge"],
    ],
)
async def test_run_gh_command_refuses_before_spawn_when_merge_targets_gated_repo(
    tmp_path, monkeypatch, args
):
    _config(tmp_path, monkeypatch, 'gated_repos = ["other/gated"]\n')
    repo, marker = _gh_repo(tmp_path, monkeypatch)  # checkout is ungated acme/widget
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[RULESETS] = (200, [])
        with pytest.raises(IdentityRefused) as excinfo:
            await _run_gh_command(args, repo)
    assert excinfo.value.code == GATED_REPO_MERGE_REFUSED
    assert not marker.exists()


async def test_run_gh_command_runs_when_pr_url_names_an_ungated_repo(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, 'gated_repos = ["other/gated"]\n')
    repo, marker = _gh_repo(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses["/repos/free/repo/rulesets"] = (200, [])
        await _run_gh_command(
            ["pr", "merge", "https://github.com/free/repo/pull/7"], repo
        )
    assert marker.exists()
