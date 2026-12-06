"""Tests for the read-only Actions policies tools (#363)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import pytest

from mcp_server_git.github import actions_policies, models
from mcp_server_git.github.actions_policies import (
    MAX_PAGES,
    github_get_actions_policy,
    github_list_actions_policies,
)
from mcp_server_git.utils.tool_failure import ToolFailure


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = None, text: str = ""):
        self.status = status
        self._body = body
        self._text = text

    async def json(self) -> Any:
        return self._body

    async def text(self) -> str:
        return self._text


class FakeClient:
    def __init__(self, responses: list[FakeResponse]):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, endpoint: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((endpoint, kwargs))
        return self.responses.pop(0)


@pytest.fixture
def install(monkeypatch):
    def _install(*responses: FakeResponse) -> FakeClient:
        client = FakeClient(list(responses))

        @asynccontextmanager
        async def ctx():
            yield client

        monkeypatch.setattr(actions_policies, "github_client_context", ctx)
        return client

    return _install


def _policy(pid: int = 1, **extra: Any) -> dict[str, Any]:
    base = {
        "id": pid,
        "name": f"p{pid}",
        "node_id": f"N{pid}",
        "enforcement": "active",
        "source_type": "Organization",
        "source": "acme",
        "conditions": {"workflow_path": {"include": ["~ALL"], "exclude": []}},
        "rules": [
            {
                "type": "restrict_action_events",
                "parameters": {"allowed_events": ["pull_request_target", "push"]},
            }
        ],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    base.update(extra)
    return base


def _page(n: int, total: int, start: int = 1) -> FakeResponse:
    body = {"total_count": total, "policies": [_policy(start + i) for i in range(n)]}
    return FakeResponse(200, body)


@pytest.mark.asyncio
async def test_list_returns_compact_lines_when_repo_target(install):
    client = install(_page(1, 1))

    result = await github_list_actions_policies("o", "r")

    assert not isinstance(result, ToolFailure)
    lines = result.splitlines()
    assert lines[0] == "1 policies for o/r"
    assert "restrict_action_events: pull_request_target,push" in lines[1]
    assert "workflow_path +[~ALL] -[]" in lines[1]
    assert client.calls[0][0] == "/repos/o/r/actions/policies"


@pytest.mark.asyncio
async def test_list_returns_org_endpoint_when_org_target(install):
    client = install(_page(1, 1))

    result = await github_list_actions_policies(org="acme")

    assert result.splitlines()[0] == "1 policies for org acme"
    assert client.calls[0][0] == "/orgs/acme/actions/policies"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"repo_owner": "o", "repo_name": "r", "org": "acme"},
        {},
        {"repo_owner": "o"},
    ],
)
async def test_list_returns_failure_without_http_when_target_invalid(install, kwargs):
    client = install()

    result = await github_list_actions_policies(**kwargs)

    assert isinstance(result, ToolFailure)
    assert client.calls == []


@pytest.mark.asyncio
async def test_get_returns_failure_without_http_when_target_invalid(install):
    client = install()

    result = await github_get_actions_policy(5, repo_owner="o", repo_name="r", org="a")

    assert isinstance(result, ToolFailure)
    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("has_parents", [True, False])
async def test_list_sends_has_parents_and_version_when_called(install, has_parents):
    client = install(_page(1, 1))

    await github_list_actions_policies(org="acme", has_parents=has_parents)

    kwargs = client.calls[0][1]
    assert kwargs["params"]["has_parents"] == str(has_parents).lower()
    assert kwargs["params"]["per_page"] == 100
    assert kwargs["api_version"] == "2026-03-10"
    assert kwargs["accept"] == "application/vnd.github+json"


@pytest.mark.asyncio
async def test_list_returns_all_policies_when_two_pages(install):
    client = install(_page(100, 101), _page(1, 101, start=101))

    result = await github_list_actions_policies(org="acme")

    assert result.splitlines()[0] == "101 policies for org acme"
    assert [c[1]["params"]["page"] for c in client.calls] == [1, 2]


@pytest.mark.asyncio
async def test_list_returns_failure_when_pages_exceed_max(install):
    install(*[_page(100, 5000, start=i * 100) for i in range(MAX_PAGES)])

    result = await github_list_actions_policies(org="acme")

    assert isinstance(result, ToolFailure)
    assert f"exceed {MAX_PAGES} pages" in result


@pytest.mark.asyncio
async def test_list_returns_zero_header_when_no_policies(install):
    install(FakeResponse(200, {"total_count": 0, "policies": []}))

    result = await github_list_actions_policies("o", "r")

    assert result == "0 policies for o/r"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404])
async def test_list_returns_failure_quoting_status_when_forbidden_or_missing(
    install, status
):
    install(FakeResponse(status, text="nope"))

    result = await github_list_actions_policies("o", "r")

    assert isinstance(result, ToolFailure)
    assert f"HTTP {status}" in result
    assert "nope" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404])
async def test_get_returns_failure_quoting_status_when_forbidden_or_missing(
    install, status
):
    install(FakeResponse(status))

    result = await github_get_actions_policy(9, org="acme")

    assert isinstance(result, ToolFailure)
    assert f"HTTP {status}" in result


@pytest.mark.asyncio
async def test_get_returns_full_policy_when_both_rule_types_and_org_conditions(
    install,
):
    policy = _policy(
        7,
        conditions={
            "workflow_path": {"include": ["~ALL"], "exclude": []},
            "repository_name": {"include": ["a*"], "exclude": ["b"], "protected": True},
        },
        rules=[
            {
                "type": "restrict_action_events",
                "parameters": {"allowed_events": ["push"]},
            },
            {
                "type": "restrict_actions_actors",
                "parameters": {
                    "allowed_actors": [{"actor_id": 4, "actor_type": "User"}]
                },
            },
        ],
    )
    client = install(FakeResponse(200, policy))

    result = await github_get_actions_policy(7, org="acme")

    assert client.calls[0][0] == "/orgs/acme/actions/policies/7"
    assert client.calls[0][1]["api_version"] == "2026-03-10"
    assert "repository_name +[a*] -[b] protected=true" in result
    assert "restrict_action_events: push" in result
    assert "restrict_actions_actors: 1 actors" in result
    assert "actor id=4 type=User" in result
    assert "enforcement: active" in result
    assert actions_policies.ALLOW_LIST_CAVEAT in result


@pytest.mark.asyncio
async def test_get_returns_workflow_path_include_exclude_when_condition_set(install):
    policy = _policy(
        conditions={"workflow_path": {"include": ["a.yml"], "exclude": ["b.yml"]}}
    )
    install(FakeResponse(200, policy))

    result = await github_get_actions_policy(1, "o", "r")

    assert "workflow_path +[a.yml] -[b.yml]" in result


@pytest.mark.asyncio
async def test_get_returns_repository_name_all_fields_when_condition_set(install):
    policy = _policy(
        conditions={
            "repository_name": {"include": ["x*"], "exclude": ["y"], "protected": False}
        }
    )
    install(FakeResponse(200, policy))

    result = await github_get_actions_policy(1, org="acme")

    assert "repository_name +[x*] -[y] protected=false" in result


@pytest.mark.asyncio
async def test_get_returns_repository_ids_when_condition_set(install):
    policy = _policy(conditions={"repository_id": {"repository_ids": [11, 22]}})
    install(FakeResponse(200, policy))

    result = await github_get_actions_policy(1, org="acme")

    assert "repository_id ids=[11,22]" in result


@pytest.mark.asyncio
async def test_get_returns_repository_property_fields_when_condition_set(install):
    policy = _policy(
        conditions={
            "repository_property": {
                "include": [
                    {
                        "name": "env",
                        "property_values": ["prod", "dev"],
                        "source": "custom",
                    }
                ],
                "exclude": [
                    {"name": "tier", "property_values": ["3"], "source": "system"}
                ],
            }
        }
    )
    install(FakeResponse(200, policy))

    result = await github_get_actions_policy(1, org="acme")

    assert (
        "repository_property +[env=[prod,dev] source=custom]"
        " -[tier=[3] source=system]" in result
    )


@pytest.mark.asyncio
async def test_list_returns_caveat_when_events_rule_present(install):
    install(_page(1, 1))

    result = await github_list_actions_policies(org="acme")

    assert result.splitlines()[-1] == actions_policies.ALLOW_LIST_CAVEAT


@pytest.mark.asyncio
async def test_list_returns_no_caveat_when_no_events_rule(install):
    install(FakeResponse(200, {"total_count": 1, "policies": [_policy(1, rules=[])]}))

    result = await github_list_actions_policies(org="acme")

    assert actions_policies.ALLOW_LIST_CAVEAT not in result


@pytest.mark.asyncio
async def test_list_continues_when_short_page_but_total_larger(install):
    client = install(_page(50, 80), _page(30, 80, start=51))

    result = await github_list_actions_policies(org="acme")

    assert result.splitlines()[0] == "80 policies for org acme"
    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_list_returns_failure_when_empty_page_but_total_larger(install):
    install(_page(50, 80), _page(0, 80))

    result = await github_list_actions_policies(org="acme")

    assert isinstance(result, ToolFailure)
    assert "incomplete" in result


@pytest.mark.asyncio
async def test_list_stops_at_short_page_when_total_missing(install):
    body = {"policies": [_policy(1)]}
    client = install(FakeResponse(200, body))

    result = await github_list_actions_policies(org="acme")

    assert result.splitlines()[0] == "1 policies for org acme"
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_list_returns_failure_when_deadline_exceeded(install, monkeypatch):
    class SlowClient:
        async def get(self, endpoint: str, **kwargs: Any) -> FakeResponse:
            await asyncio.sleep(1)
            return _page(1, 1)

    @asynccontextmanager
    async def ctx():
        yield SlowClient()

    monkeypatch.setattr(actions_policies, "github_client_context", ctx)
    monkeypatch.setattr(actions_policies, "LIST_TIMEOUT_S", 0.01)

    result = await github_list_actions_policies(org="acme")

    assert isinstance(result, ToolFailure)
    assert "timed out" in result


@pytest.mark.parametrize(
    "model", [models.GitHubListActionsPolicies, models.GitHubGetActionsPolicy]
)
def test_schema_requires_exactly_one_target_when_published(model):
    schema = model.model_json_schema()

    assert len(schema["oneOf"]) == 2
    assert schema["oneOf"][0]["required"] == ["org"]
    assert schema["oneOf"][1]["required"] == ["repo_owner", "repo_name"]


@pytest.mark.asyncio
async def test_get_returns_repo_endpoint_when_repo_target(install):
    client = install(FakeResponse(200, _policy(3)))

    result = await github_get_actions_policy(3, repo_owner="o", repo_name="r")

    assert client.calls[0][0] == "/repos/o/r/actions/policies/3"
    assert result.startswith("Actions policy 3 for o/r:")
