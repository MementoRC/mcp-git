"""Unit tests for the fork PR contributor approval tools.

- github_get_fork_pr_approval: success, 403/404/500, auth and connection errors
- github_update_fork_pr_approval: enum rejection before any API call, PUT then
  GET confirm, 403/404 on PUT, confirm mismatch/failure, registry exposure
"""

from unittest.mock import MagicMock, patch

import pytest

from mcp_server_git.github.api import (
    github_get_fork_pr_approval,
    github_update_fork_pr_approval,
)
from mcp_server_git.lean.interface import GitLeanInterface

CTX = "mcp_server_git.github.fork_pr_approval.github_client_context"
ENDPOINT = "/repos/owner/repo/actions/permissions/fork-pr-contributor-approval"
VALID = [
    "first_time_contributors_new_to_github",
    "first_time_contributors",
    "all_external_contributors",
]


class FakeResponse:
    def __init__(
        self,
        status: int,
        body: object = None,
        text: str = "",
        headers: dict | None = None,
    ):
        self.status = status
        self.headers = headers or {}
        self._body = {} if body is None else body
        self._text = text

    async def json(self):
        return self._body

    async def text(self):
        return self._text


class FakeClient:
    """Records calls and returns queued responses per HTTP method."""

    def __init__(self, puts=(), gets=()):
        self._puts = list(puts)
        self._gets = list(gets)
        self.put_calls: list[tuple] = []
        self.get_calls: list[tuple] = []

    async def put(self, url, **kwargs):
        self.put_calls.append((url, kwargs))
        item = self._puts.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        return self._gets.pop(0)


def _run_with_client(client):
    patcher = patch(CTX)
    ctx = patcher.start()
    ctx.return_value.__aenter__.return_value = client
    return patcher, ctx


@pytest.fixture
def client_ctx():
    """Yield an installer: client_ctx(client) -> patched github_client_context."""
    patchers = []

    def install(client):
        patcher, ctx = _run_with_client(client)
        patchers.append(patcher)
        return ctx

    yield install
    for patcher in patchers:
        patcher.stop()


class TestGetForkPrApproval:
    @pytest.mark.asyncio
    async def test_get_fork_pr_approval_returns_policy_when_status_200(
        self, client_ctx
    ):
        client = FakeClient(
            gets=[FakeResponse(200, {"approval_policy": "all_external_contributors"})]
        )
        client_ctx(client)

        result = await github_get_fork_pr_approval("owner", "repo")

        assert client.get_calls == [(ENDPOINT, {})]
        assert "approval_policy: all_external_contributors" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "expected"),
        [(404, "not found"), (403, "Forbidden")],
    )
    async def test_get_fork_pr_approval_returns_clear_message_when_status_403_or_404(
        self, client_ctx, status, expected
    ):
        client = FakeClient(gets=[FakeResponse(status)])
        client_ctx(client)

        result = await github_get_fork_pr_approval("owner", "repo")

        assert client.get_calls == [(ENDPOINT, {})]
        assert "❌" in result
        assert expected in result
        assert "owner/repo" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("response", "detail"),
        [
            (FakeResponse(403, headers={"X-RateLimit-Remaining": "0"}), None),
            (FakeResponse(403, headers={"Retry-After": "30"}), None),
            (FakeResponse(403, text="API rate limit exceeded"), "rate limit exceeded"),
        ],
    )
    async def test_get_fork_pr_approval_returns_rate_limit_message_when_403_rate_limited(
        self, client_ctx, response, detail
    ):
        client = FakeClient(gets=[response])
        client_ctx(client)

        result = await github_get_fork_pr_approval("owner", "repo")

        assert client.get_calls == [(ENDPOINT, {})]
        assert "rate limit" in result
        assert "lacks admin" not in result

    @pytest.mark.asyncio
    async def test_get_fork_pr_approval_returns_response_details_when_403_forbidden(
        self, client_ctx
    ):
        client_ctx(FakeClient(gets=[FakeResponse(403, text="Resource not accessible")]))

        result = await github_get_fork_pr_approval("owner", "repo")

        assert "Forbidden" in result
        assert "Resource not accessible" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{}, {"approval_policy": None}, ["x"]])
    async def test_get_fork_pr_approval_returns_failure_when_policy_missing(
        self, client_ctx, body
    ):
        client_ctx(FakeClient(gets=[FakeResponse(200, body)]))

        result = await github_get_fork_pr_approval("owner", "repo")

        assert "❌" in result
        assert "no approval_policy" in result
        assert "N/A" not in result

    @pytest.mark.asyncio
    async def test_get_fork_pr_approval_returns_status_and_body_when_status_500(
        self, client_ctx
    ):
        client_ctx(FakeClient(gets=[FakeResponse(500, text="boom")]))

        result = await github_get_fork_pr_approval("owner", "repo")

        assert "Failed to get fork PR approval policy" in result
        assert "500" in result
        assert "boom" in result

    @pytest.mark.asyncio
    async def test_get_fork_pr_approval_returns_auth_failure_when_value_error(
        self, client_ctx
    ):
        ctx = client_ctx(FakeClient())
        ctx.return_value.__aenter__.side_effect = ValueError("token missing")

        result = await github_get_fork_pr_approval("owner", "repo")

        assert "❌" in result
        assert "token missing" in result

    @pytest.mark.asyncio
    async def test_get_fork_pr_approval_returns_network_failure_when_connection_error(
        self, client_ctx
    ):
        ctx = client_ctx(FakeClient())
        ctx.return_value.__aenter__.side_effect = ConnectionError("timeout")

        result = await github_get_fork_pr_approval("owner", "repo")

        assert "Network connection failed" in result
        assert "timeout" in result


class TestUpdateForkPrApproval:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", VALID)
    async def test_update_fork_pr_approval_returns_confirmed_value_when_policy_valid(
        self, client_ctx, policy
    ):
        client = FakeClient(
            puts=[FakeResponse(204)],
            gets=[FakeResponse(200, {"approval_policy": policy})],
        )
        client_ctx(client)

        result = await github_update_fork_pr_approval("owner", "repo", policy)

        assert client.put_calls == [(ENDPOINT, {"json": {"approval_policy": policy}})]
        assert client.get_calls == [(ENDPOINT, {})]
        assert "✅" in result
        assert f"approval_policy (confirmed): {policy}" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad", ["", "all", "ALL_EXTERNAL_CONTRIBUTORS", "none", "first_time"]
    )
    async def test_update_fork_pr_approval_returns_failure_without_http_when_policy_invalid(
        self, client_ctx, bad
    ):
        client = FakeClient()
        ctx = client_ctx(client)

        result = await github_update_fork_pr_approval("owner", "repo", bad)

        assert "❌" in result
        assert "approval_policy must be one of" in result
        for valid in VALID:
            assert valid in result
        assert client.put_calls == []
        assert client.get_calls == []
        ctx.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "expected"),
        [(404, "not found"), (403, "Forbidden")],
    )
    async def test_update_fork_pr_approval_returns_clear_message_when_put_403_or_404(
        self, client_ctx, status, expected
    ):
        client = FakeClient(puts=[FakeResponse(status)])
        client_ctx(client)

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert client.put_calls == [
            (ENDPOINT, {"json": {"approval_policy": "all_external_contributors"}})
        ]
        assert "❌" in result
        assert expected in result
        assert "owner/repo" in result
        assert client.get_calls == []

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_confirmed_when_put_raises_but_applied(
        self, client_ctx
    ):
        policy = "all_external_contributors"
        client = FakeClient(
            puts=[TimeoutError("read timed out")],
            gets=[FakeResponse(200, {"approval_policy": policy})],
        )
        client_ctx(client)

        result = await github_update_fork_pr_approval("owner", "repo", policy)

        assert len(client.get_calls) == 1
        assert f"approval_policy (confirmed): {policy}" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_outcome_unknown_when_put_raises_and_confirm_fails(
        self, client_ctx
    ):
        client = FakeClient(
            puts=[ConnectionError("reset")], gets=[FakeResponse(500, text="boom")]
        )
        client_ctx(client)

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "❌" in result
        assert "outcome unknown" in result
        assert "reset" in result
        assert len(client.get_calls) == 1

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_actual_put_status_when_put_200_confirm_fails(
        self, client_ctx
    ):
        client_ctx(
            FakeClient(puts=[FakeResponse(200)], gets=[FakeResponse(500, text="boom")])
        )

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "accepted (PUT 200)" in result
        assert "PUT 204" not in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_status_and_body_when_put_422(
        self, client_ctx
    ):
        client_ctx(FakeClient(puts=[FakeResponse(422, text="Unprocessable")]))

        result = await github_update_fork_pr_approval(
            "owner", "repo", "first_time_contributors"
        )

        assert "Failed to update fork PR approval policy" in result
        assert "422" in result
        assert "Unprocessable" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_real_state_when_confirm_differs(
        self, client_ctx
    ):
        client_ctx(
            FakeClient(
                puts=[FakeResponse(204)],
                gets=[
                    FakeResponse(200, {"approval_policy": "first_time_contributors"})
                ],
            )
        )

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "❌" in result
        assert "first_time_contributors" in result
        assert "all_external_contributors" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_unconfirmed_when_confirm_get_500(
        self, client_ctx
    ):
        client_ctx(
            FakeClient(puts=[FakeResponse(204)], gets=[FakeResponse(500, text="boom")])
        )

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "❌" in result
        assert "accepted (PUT 204) but could not be confirmed" in result
        assert "500" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_unconfirmed_when_confirm_get_403(
        self, client_ctx
    ):
        client_ctx(
            FakeClient(puts=[FakeResponse(204)], gets=[FakeResponse(403, text="nope")])
        )

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "❌" in result
        assert "accepted (PUT 204) but could not be confirmed" in result
        assert "Forbidden" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_unconfirmed_when_confirm_get_raises(
        self, client_ctx
    ):
        client = FakeClient(puts=[FakeResponse(204)])
        client_ctx(client)

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "accepted (PUT 204) but could not be confirmed" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_mismatch_when_confirm_body_not_dict(
        self, client_ctx
    ):
        client_ctx(
            FakeClient(
                puts=[FakeResponse(204)], gets=[FakeResponse(200, ["unexpected"])]
            )
        )

        result = await github_update_fork_pr_approval(
            "owner", "repo", "all_external_contributors"
        )

        assert "❌" in result
        assert "Confirmed policy is None" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_auth_failure_when_value_error(
        self, client_ctx
    ):
        ctx = client_ctx(FakeClient())
        ctx.return_value.__aenter__.side_effect = ValueError("token missing")

        result = await github_update_fork_pr_approval(
            "owner", "repo", "first_time_contributors"
        )

        assert "token missing" in result

    @pytest.mark.asyncio
    async def test_update_fork_pr_approval_returns_network_failure_when_connection_error(
        self, client_ctx
    ):
        ctx = client_ctx(FakeClient())
        ctx.return_value.__aenter__.side_effect = ConnectionError("timeout")

        result = await github_update_fork_pr_approval(
            "owner", "repo", "first_time_contributors"
        )

        assert "Network connection failed" in result


class TestRegistryExposure:
    def test_registry_exposes_tools_when_github_domain_with_mutating_marker(self):
        registry = GitLeanInterface(MagicMock(), MagicMock(), MagicMock()).tool_registry

        get_tool = registry["github_get_fork_pr_approval"]
        upd_tool = registry["github_update_fork_pr_approval"]

        assert get_tool.domain == "github"
        assert upd_tool.domain == "github"
        assert upd_tool.description.startswith("MUTATING:")
        assert not get_tool.description.startswith("MUTATING:")
        assert {"repo_owner", "repo_name"} <= set(upd_tool.schema["properties"])
        assert "approval_policy" in upd_tool.schema["required"]
        assert "fork pr" in get_tool.keywords
        assert "fork pr" in upd_tool.keywords
        assert "contributor approval" in get_tool.keywords
        assert "contributor approval" in upd_tool.keywords
        assert set(upd_tool.schema["properties"]["approval_policy"]["enum"]) == set(
            VALID
        )
