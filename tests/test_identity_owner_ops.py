"""Owner-only operations are refused, never performed (issue #362, PR 2).

Primary gate: the ``requires_owner`` registry tag. Backstop: the endpoint table
enforced in the GitHub client layer. A local aiohttp server stands in for GitHub.
"""

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest

from mcp_server_git.github import client as client_module
from mcp_server_git.github.client import github_client_context
from mcp_server_git.identity.owner_ops import (
    OWNER_ONLY_REST,
    check_graphql,
    check_rest,
    is_owner_only,
)
from mcp_server_git.identity.refusal import OWNER_OPERATION_REFUSED, IdentityRefused
from mcp_server_git.lean.interface import GitLeanInterface, ToolDefinition
from mcp_server_git.lean.meta_tools import _execute_registered_tool
from tests._fake_github_api import VALID_PAT, serve_fake_api

REPO = "repos/acme/widget"
OWNER_ONLY_CALLS = [
    ("PUT", f"/{REPO}/branches/main/protection"),
    ("DELETE", f"/{REPO}/branches/release/1.x/protection"),
    ("PUT", f"/{REPO}/branches/main/protection/required_signatures"),
    ("POST", f"/{REPO}/rulesets"),
    ("PUT", f"/{REPO}/rulesets/7"),
    ("POST", "/orgs/acme/rulesets"),
    ("PATCH", f"/{REPO}"),
    ("DELETE", f"/{REPO}"),
    ("POST", f"/{REPO}/transfer"),
    ("PUT", f"/{REPO}/actions/permissions"),
    ("PUT", f"/{REPO}/actions/permissions/workflow"),
    ("PUT", f"/{REPO}/actions/permissions/fork-pr-contributor-approval"),
    ("PUT", f"/{REPO}/actions/secrets/TOKEN"),
    ("PUT", f"/{REPO}/actions/variables/NAME"),
    ("PUT", f"/{REPO}/environments/prod"),
    ("PUT", f"/{REPO}/collaborators/mallory"),
    ("DELETE", f"/{REPO}/collaborators/mallory"),
    ("POST", f"/{REPO}/hooks"),
    ("POST", f"/{REPO}/keys"),
    ("PUT", f"/{REPO}/vulnerability-alerts"),
    ("DELETE", f"/{REPO}/automated-security-fixes"),
    ("PATCH", f"/{REPO}/code-scanning/default-setup"),
    ("PUT", "/orgs/acme/actions/permissions"),
    ("PUT", "/orgs/acme/actions/permissions/repositories/1"),
    ("PUT", "/orgs/acme/actions/secrets/TOKEN"),
    ("POST", "/orgs/acme/actions/runner-groups"),
    ("POST", "/orgs/acme/hooks"),
]
ALLOWED_CALLS = [
    ("GET", f"/{REPO}/branches/main/protection"),
    ("GET", f"/{REPO}/rulesets/7"),
    ("GET", f"/{REPO}/actions/permissions"),
    ("GET", f"/{REPO}/collaborators"),
    ("GET", f"/{REPO}"),
    ("POST", f"/{REPO}/issues"),
    ("PUT", f"/{REPO}/pulls/3/merge"),
    ("POST", f"/{REPO}/pulls/3/comments/9/replies"),
    ("PATCH", f"/{REPO}/pulls/3"),
]
OWNER_ONLY_MUTATION = (
    "mutation { updateBranchProtectionRule(input: {}) { clientMutationId } }"
)
OWNER_ONLY_MUTATION_ALIASED = (
    'mutation { a: deleteRepository (input: {repositoryId: "x"}) { clientMutationId } }'
)


COMMENTED_MUTATION = (
    "mutation { deleteRepository # note\n"
    '  (input: {repositoryId: "x"}) { clientMutationId } }'
)
ENVIRONMENT_MUTATIONS = [
    f"mutation {{ {name}(input: {{}}) {{ clientMutationId }} }}"
    for name in ("createEnvironment", "updateEnvironment", "createRepositoryWebhook")
]


@pytest.fixture
def valid_pat_env(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", VALID_PAT)


def test_table_has_entries_when_enumerated():
    assert len(OWNER_ONLY_REST) == 18


@pytest.mark.parametrize(("method", "path"), OWNER_ONLY_CALLS)
def test_check_rest_raises_owner_refusal_when_endpoint_is_owner_only(method, path):
    with pytest.raises(IdentityRefused) as excinfo:
        check_rest(method, path)
    assert excinfo.value.code == OWNER_OPERATION_REFUSED
    assert "web UI as the owner" in excinfo.value.hint


@pytest.mark.parametrize(("method", "path"), ALLOWED_CALLS)
def test_check_rest_returns_when_call_is_read_only_or_not_owner_only(method, path):
    check_rest(method, path)
    assert not is_owner_only(method, path)


def test_check_rest_ignores_query_string_when_matching():
    with pytest.raises(IdentityRefused):
        check_rest("PUT", f"/{REPO}/rulesets/7?x=1")


@pytest.mark.parametrize(
    "query",
    [
        OWNER_ONLY_MUTATION,
        OWNER_ONLY_MUTATION_ALIASED,
        COMMENTED_MUTATION,
        *ENVIRONMENT_MUTATIONS,
    ],
)
def test_check_graphql_raises_owner_refusal_when_mutation_is_owner_only(query):
    with pytest.raises(IdentityRefused) as excinfo:
        check_graphql(query)
    assert excinfo.value.code == OWNER_OPERATION_REFUSED


def test_check_graphql_returns_when_mutation_is_not_owner_only():
    check_graphql(
        'mutation { resolveReviewThread(input: {threadId: "x"}) { clientMutationId } }'
    )
    check_graphql('query { repository(owner: "a", name: "b") { id } }')


async def test_client_refuses_owner_only_rest_call_without_http_when_tool_untagged(
    monkeypatch, valid_pat_env
):
    async with serve_fake_api(monkeypatch) as fake:
        async with github_client_context() as client:
            with pytest.raises(IdentityRefused) as excinfo:
                await client.put(f"/{REPO}/branches/main/protection", json={})
    assert excinfo.value.code == OWNER_OPERATION_REFUSED
    assert fake.requests == []


async def test_client_refuses_owner_only_graphql_mutation_without_http_when_untagged(
    monkeypatch, valid_pat_env
):
    async with serve_fake_api(monkeypatch) as fake:
        async with github_client_context() as client:
            with pytest.raises(IdentityRefused) as excinfo:
                await client.graphql(OWNER_ONLY_MUTATION)
    assert excinfo.value.code == OWNER_OPERATION_REFUSED
    assert fake.requests == []


async def test_client_sends_read_only_calls_when_endpoint_is_on_the_table(
    monkeypatch, valid_pat_env
):
    async with serve_fake_api(monkeypatch) as fake:
        async with github_client_context() as client:
            response = await client.get(f"/{REPO}/branches/main/protection")
    assert response.status == 200
    assert fake.requests == [("GET", f"/{REPO}/branches/main/protection")]


def _interface_with_tagged_probe(ran: list[str]) -> GitLeanInterface:
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    iface.register_tool(
        ToolDefinition(
            name="probe_owner_only",
            implementation=lambda **_: ran.append("ran"),
            description="tagged probe",
            schema={"type": "object"},
            domain="test",
            requires_owner=True,
        )
    )
    return iface


async def test_execute_tool_direct_refuses_tagged_tool_before_running_when_requires_owner():
    ran: list[str] = []
    iface = _interface_with_tagged_probe(ran)
    result = await iface.execute_tool_direct(
        "probe_owner_only", {"repo_owner": "acme", "repo_name": "widget"}
    )
    assert result["status"] == "error"
    assert OWNER_OPERATION_REFUSED in result["error"]
    assert "web UI as the owner" in result["error"]
    assert ran == []


async def test_execute_tool_refuses_tagged_tool_before_running_when_requires_owner():
    ran: list[str] = []
    iface = _interface_with_tagged_probe(ran)
    result = await _execute_registered_tool(
        iface, "probe_owner_only", {"repo_owner": "acme", "repo_name": "widget"}
    )
    assert result["status"] == "error"
    assert OWNER_OPERATION_REFUSED in result["error"]
    assert ran == []


async def test_execute_tool_direct_makes_no_http_call_when_real_tool_requires_owner(
    monkeypatch, valid_pat_env
):
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    async with serve_fake_api(monkeypatch) as fake:
        result = await iface.execute_tool_direct(
            "github_update_branch_protection",
            {"repo_owner": "acme", "repo_name": "widget", "branch": "main"},
        )
    assert OWNER_OPERATION_REFUSED in result["error"]
    assert fake.requests == []


def _dummy(prop: dict[str, Any], defs: dict[str, Any]) -> Any:
    if "$ref" in prop:
        prop = defs[prop["$ref"].rsplit("/", 1)[-1]]
    if "enum" in prop:
        return prop["enum"][0]
    for alt in prop.get("anyOf", []):
        if alt.get("type") != "null":
            return _dummy(alt, defs)
    kinds = {"integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}
    return kinds.get(prop.get("type", ""), "x")


# Free-text parameters that tools validate against a fixed vocabulary.
VOCABULARY = {
    "allowed_actions": "all",
    "default_workflow_permissions": "read",
    "approval_policy": "first_time_contributors",
}


def _param_sets(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Required-only, then every parameter filled (some tools act only on options)."""
    props, defs = schema.get("properties", {}), schema.get("$defs", {})
    required = set(schema.get("required", []))
    values = {n: VOCABULARY.get(n) or _dummy(p, defs) for n, p in props.items()}
    return [{n: v for n, v in values.items() if n in required}, values]


async def _run(tool: ToolDefinition) -> None:
    for params in _param_sets(tool.schema):
        try:
            await asyncio.wait_for(_call(tool, params), timeout=3)
        except Exception:  # dummy params: tools may fail, only the requests matter
            continue


async def _call(tool: ToolDefinition, params: dict[str, Any]) -> None:
    result = tool.implementation(**params)
    if asyncio.iscoroutine(result):
        await result


async def test_registry_tools_hitting_owner_only_endpoints_carry_requires_owner_when_enumerated(
    monkeypatch, valid_pat_env
):
    """Run every github tool with dummy params and record what the client layer sees."""
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    tools = {n: t for n, t in iface.tool_registry.items() if t.domain == "github"}
    assert len(tools) > 50  # guards against an accidentally empty enumeration
    hit: set[str] = set()
    current: list[str] = []

    def see_rest(method: str, endpoint: str) -> None:
        if is_owner_only(method, endpoint):
            hit.add(current[0])

    def see_graphql(query: str) -> None:
        try:
            check_graphql(query)
        except IdentityRefused:
            hit.add(current[0])

    monkeypatch.setattr(client_module, "check_rest", see_rest)
    monkeypatch.setattr(client_module, "check_graphql", see_graphql)
    async with serve_fake_api(monkeypatch):
        for name, tool in tools.items():
            current[:] = [name]
            await _run(tool)

    tagged = {n for n, t in tools.items() if t.requires_owner}
    assert sorted(hit - tagged) == []  # reaches the table, not tagged
    assert sorted(tagged - hit) == []  # tagged, yet the table does not cover it
