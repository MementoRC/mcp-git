"""Agents never merge on oracle-gated repos (board oracle-git-configuration seq 68).

Real TOML in ``tmp_path``; a local aiohttp server plays GitHub.
"""

import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import git
import pytest

from mcp_server_git.github import client as client_module
from mcp_server_git.github.cli import gh_merge_pr
from mcp_server_git.github.client import github_client_context
from mcp_server_git.github.pr_actions import github_merge_pr
from mcp_server_git.identity import merge_gate
from mcp_server_git.identity.config import IdentityError
from mcp_server_git.identity.context import identity_scope
from mcp_server_git.identity.merge_routes import MERGE_GRAPHQL_FIELDS, rest_merge_slug
from mcp_server_git.identity.policy import current_policy, init_policy
from mcp_server_git.identity.refusal import GATED_REPO_MERGE_REFUSED, IdentityRefused
from mcp_server_git.lean.interface import GitLeanInterface
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._fake_github_api import FakeApi, serve_fake_api
from tests.test_identity_owner_ops import _run

REPO = {"repo_owner": "acme", "repo_name": "widget"}
RULESETS = "/repos/acme/widget/rulesets"
MERGE = "/repos/acme/widget/pulls/3/merge"
MERGED = (200, {"merged": True, "message": "Pull Request successfully merged"})
ORACLE = {"id": 1, "name": "oracle-ruleset", "enforcement": "active"}
GATED_CONFIG = 'gated_repos = ["Acme/Widget"]\n'


def _config(tmp_path: Path, monkeypatch, policy: str = "") -> None:
    cfg = tmp_path / "identities.toml"
    cfg.write_text(f"[policy]\n{policy}")
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)


def _serve_merge(fake: FakeApi, rulesets) -> None:
    fake.responses[RULESETS] = rulesets
    fake.responses[MERGE] = MERGED


def _merge_attempts(fake: FakeApi) -> list[tuple[str, str]]:
    return [r for r in fake.requests if rest_merge_slug(*r)]


def _assert_refused(result, fake: FakeApi) -> None:
    assert isinstance(result, ToolFailure)
    assert result.startswith(GATED_REPO_MERGE_REFUSED)
    assert "Agents never merge on oracle-gated repos" in result
    assert _merge_attempts(fake) == []


async def test_github_merge_pr_refuses_when_repo_is_configured_gated(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, GATED_CONFIG)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert ("GET", RULESETS) not in fake.requests


async def test_github_merge_pr_refuses_when_oracle_ruleset_is_active(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [{"name": "other", "enforcement": "active"}, ORACLE]))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)


async def test_github_merge_pr_refuses_when_custom_ruleset_name_is_configured(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, 'gated_ruleset_names = ["My-Gate"]\n')
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [{"name": "my-gate", "enforcement": "active"}]))
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)


@pytest.mark.parametrize(
    "outcome",
    [
        (500, {"message": "boom"}),
        (403, {"message": "Resource not accessible"}),
        (404, {"message": "Not Found"}),
        (200, {"not": "a list"}),
    ],
)
async def test_github_merge_pr_refuses_fail_closed_when_ruleset_lookup_errors(
    tmp_path, monkeypatch, outcome
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, outcome)
        result = await github_merge_pr(**REPO, pr_number=3)
    _assert_refused(result, fake)
    assert "Could not verify" in result


async def test_github_merge_pr_retries_lookup_when_previous_lookup_failed(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (500, {}))
        await github_merge_pr(**REPO, pr_number=3)
        fake.responses[RULESETS] = (200, [])
        result = await github_merge_pr(**REPO, pr_number=3)
    assert result == "✅ Pull Request successfully merged"
    assert fake.requests.count(("GET", RULESETS)) == 2


async def test_github_merge_pr_merges_when_repo_is_not_gated(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        result = await github_merge_pr(**REPO, pr_number=3)
    assert result == "✅ Pull Request successfully merged"
    assert ("PUT", MERGE) in fake.requests


@pytest.mark.parametrize("enforcement", ["evaluate", "disabled"])
async def test_github_merge_pr_merges_when_oracle_ruleset_is_not_active(
    tmp_path, monkeypatch, enforcement
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [{**ORACLE, "enforcement": enforcement}]))
        result = await github_merge_pr(**REPO, pr_number=3)
    assert result == "✅ Pull Request successfully merged"


async def test_github_merge_pr_looks_up_rulesets_once_when_called_twice(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        await github_merge_pr(**REPO, pr_number=3)
        await github_merge_pr(**REPO, pr_number=3)
    assert fake.requests.count(("GET", RULESETS)) == 1


async def test_github_merge_pr_looks_up_again_when_cache_entry_expired(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, []))
        await github_merge_pr(**REPO, pr_number=3)
        merge_gate._cache["acme/widget"] = (time.monotonic() - 1, frozenset(), 0)
        fake.responses[RULESETS] = (200, [ORACLE])
        result = await github_merge_pr(**REPO, pr_number=3)
    assert isinstance(result, ToolFailure)
    assert result.startswith(GATED_REPO_MERGE_REFUSED)
    assert len(_merge_attempts(fake)) == 1  # only the first, pre-expiry merge


@pytest.mark.parametrize("field", sorted(MERGE_GRAPHQL_FIELDS))
async def test_client_graphql_refuses_merge_mutation_when_repo_is_gated(
    tmp_path, monkeypatch, field
):
    _config(tmp_path, monkeypatch, GATED_CONFIG)
    query = f"mutation {{ {field}(input: {{}}) {{ clientMutationId }} }}"
    async with serve_fake_api(monkeypatch) as fake:
        with identity_scope(REPO):
            async with github_client_context() as client:
                with pytest.raises(IdentityRefused) as excinfo:
                    await client.graphql(query)
    assert excinfo.value.code == GATED_REPO_MERGE_REFUSED
    assert ("POST", "/graphql") not in fake.requests


async def test_client_graphql_refuses_merge_mutation_when_repo_is_unknown(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    query = "mutation { mergePullRequest(input: {}) { clientMutationId } }"
    async with serve_fake_api(monkeypatch) as fake:
        async with github_client_context() as client:
            with pytest.raises(IdentityRefused) as excinfo:
                await client.graphql(query)
    assert excinfo.value.code == GATED_REPO_MERGE_REFUSED
    assert fake.requests == []


async def test_client_graphql_sends_merge_mutation_when_repo_is_not_gated(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    query = "mutation { enablePullRequestAutoMerge(input: {}) { clientMutationId } }"
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[RULESETS] = (200, [])
        with identity_scope(REPO):
            async with github_client_context() as client:
                await client.graphql(query)
    assert ("POST", "/graphql") in fake.requests


async def test_client_post_refuses_branch_merge_when_repo_is_gated(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, GATED_CONFIG)
    async with serve_fake_api(monkeypatch) as fake:
        async with github_client_context() as client:
            with pytest.raises(IdentityRefused) as excinfo:
                await client.post("/repos/acme/widget/merges", json={})
    assert excinfo.value.code == GATED_REPO_MERGE_REFUSED
    assert fake.requests == []


async def test_execute_tool_direct_refuses_without_http_when_repo_is_configured_gated(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, GATED_CONFIG)
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    async with serve_fake_api(monkeypatch) as fake:
        result = await iface.execute_tool_direct(
            "github_merge_pr", {**REPO, "pr_number": 3}
        )
    assert result["status"] == "error"
    assert GATED_REPO_MERGE_REFUSED in result["error"]
    assert fake.requests == []


async def test_execute_tool_direct_refuses_before_merge_when_oracle_ruleset_active(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    async with serve_fake_api(monkeypatch) as fake:
        _serve_merge(fake, (200, [ORACLE]))
        result = await iface.execute_tool_direct(
            "github_merge_pr", {**REPO, "pr_number": 3}
        )
    assert GATED_REPO_MERGE_REFUSED in result["error"]
    assert _merge_attempts(fake) == []


async def test_registry_tools_that_hit_merge_routes_carry_merges_pr_when_enumerated(
    tmp_path, monkeypatch
):
    """Run every github tool with dummy params; compare what reaches a merge route."""
    _config(tmp_path, monkeypatch)
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    tools = {n: t for n, t in iface.tool_registry.items() if t.domain == "github"}
    assert len(tools) > 50  # guards against an accidentally empty enumeration
    hit: set[str] = set()
    current: list[str] = []

    async def see_rest(method: str, endpoint: str, token: str | None) -> None:
        if rest_merge_slug(method, endpoint):
            hit.add(current[0])

    async def see_graphql(query: str, token: str | None) -> None:
        if any(field in query for field in MERGE_GRAPHQL_FIELDS):
            hit.add(current[0])

    monkeypatch.setattr(client_module, "refuse_rest_merge", see_rest)
    monkeypatch.setattr(client_module, "refuse_graphql_merge", see_graphql)
    async with serve_fake_api(monkeypatch):
        for name, tool in tools.items():
            current[:] = [name]
            await _run(tool)

    tagged = {n for n, t in tools.items() if t.merges_pr}
    assert "github_merge_pr" in hit
    assert sorted(hit - tagged) == []  # can merge, not tagged
    assert sorted(tagged - hit) == []  # tagged, yet never reaches a merge route


def test_registry_has_no_gh_backed_tool_when_merge_guard_enumerates():
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    gh_backed = [
        name
        for name, tool in iface.tool_registry.items()
        if str(getattr(tool.implementation, "__module__", "")).endswith("github.cli")
    ]
    assert gh_backed == []  # a gh-backed tool needs its own merge coverage here


def _gh_repo(tmp_path: Path, monkeypatch) -> tuple[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "gh-invoked"
    script = bin_dir / "gh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\necho merged\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    path = tmp_path / "work"
    git.Repo.init(path).create_remote("origin", "https://github.com/acme/widget.git")
    return str(path), marker


async def test_gh_merge_pr_refuses_before_spawn_when_repo_is_gated(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, GATED_CONFIG)
    repo, marker = _gh_repo(tmp_path, monkeypatch)
    result = await gh_merge_pr(repo, 7)
    assert isinstance(result, ToolFailure)
    assert result.startswith(GATED_REPO_MERGE_REFUSED)
    assert not marker.exists()


async def test_gh_merge_pr_refuses_before_spawn_when_oracle_ruleset_active(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    repo, marker = _gh_repo(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[RULESETS] = (200, [ORACLE])
        result = await gh_merge_pr(repo, 7)
    assert result.startswith(GATED_REPO_MERGE_REFUSED)
    assert not marker.exists()


async def test_gh_merge_pr_merges_when_repo_is_not_gated(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    repo, marker = _gh_repo(tmp_path, monkeypatch)
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[RULESETS] = (200, [])
        result = await gh_merge_pr(repo, 7)
    assert result.startswith("✅ Pull request #7 merged")
    assert marker.exists()


def test_current_policy_defaults_gate_to_oracle_ruleset_when_keys_absent(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    policy = current_policy()
    assert policy.gated_repos == frozenset()
    assert policy.gated_ruleset_names == {"oracle-ruleset"}


def test_current_policy_reloads_gated_repos_when_mtime_changes(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, 'gated_repos = ["A/b"]\n')
    assert current_policy().gated_repos == {"a/b"}
    cfg = Path(os.environ["MCP_GIT_IDENTITIES"])
    cfg.write_text('[policy]\ngated_repos = ["a/b", "C/d"]\n')
    os.utime(cfg, ns=(time.time_ns(), time.time_ns() + 10_000_000_000))
    assert current_policy().gated_repos == {"a/b", "c/d"}


@pytest.mark.parametrize("key", ["gated_repos", "gated_ruleset_names"])
def test_current_policy_raises_when_gate_key_is_not_a_string_list(
    tmp_path, monkeypatch, key
):
    _config(tmp_path, monkeypatch, f"{key} = 3\n")
    with pytest.raises(IdentityError, match=key):
        init_policy()
