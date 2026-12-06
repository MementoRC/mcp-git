"""Unit tests for the fork PR contributor approval tools.

- github_get_fork_pr_approval: success, 403/404/500, auth and connection errors
- github_update_fork_pr_approval: enum rejection before any API call, PUT then
  GET confirm, 403/404 on PUT, confirm mismatch, registry exposure
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_server_git.github.api import (
    github_get_fork_pr_approval,
    github_update_fork_pr_approval,
)
from mcp_server_git.lean.interface import GitLeanInterface

CTX = "mcp_server_git.github.permissions.github_client_context"
ENDPOINT = "/repos/owner/repo/actions/permissions/fork-pr-contributor-approval"
VALID = [
    "first_time_contributors_new_to_github",
    "first_time_contributors",
    "all_external_contributors",
]


def _response(status: int, body: dict | None = None, text: str = "") -> AsyncMock:
    resp = AsyncMock()
    resp.status = status
    resp.json = AsyncMock(return_value=body or {})
    resp.text = AsyncMock(return_value=text)
    return resp


class TestGetForkPrApproval:
    @pytest.mark.asyncio
    async def test_returns_approval_policy_when_200(self):
        client = MagicMock()
        client.get = AsyncMock(
            return_value=_response(
                200, {"approval_policy": "all_external_contributors"}
            )
        )
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_get_fork_pr_approval("owner", "repo")

        client.get.assert_awaited_once_with(ENDPOINT)
        assert "approval_policy: all_external_contributors" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "expected"),
        [(404, "not found"), (403, "Forbidden")],
    )
    async def test_clear_message_when_403_or_404(self, status, expected):
        client = MagicMock()
        client.get = AsyncMock(return_value=_response(status))
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_get_fork_pr_approval("owner", "repo")

        assert "❌" in result
        assert expected in result
        assert "owner/repo" in result

    @pytest.mark.asyncio
    async def test_generic_error_quotes_status_and_body_when_500(self):
        client = MagicMock()
        client.get = AsyncMock(return_value=_response(500, text="boom"))
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_get_fork_pr_approval("owner", "repo")

        assert "Failed to get fork PR approval policy" in result
        assert "500" in result
        assert "boom" in result

    @pytest.mark.asyncio
    async def test_auth_error_reported(self):
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.side_effect = ValueError("token missing")
            result = await github_get_fork_pr_approval("owner", "repo")

        assert "❌" in result
        assert "token missing" in result

    @pytest.mark.asyncio
    async def test_connection_error_reported(self):
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.side_effect = ConnectionError("timeout")
            result = await github_get_fork_pr_approval("owner", "repo")

        assert "Network connection failed" in result
        assert "timeout" in result


class TestUpdateForkPrApproval:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", VALID)
    async def test_put_then_get_confirms_value_when_valid_policy(self, policy):
        client = MagicMock()
        client.put = AsyncMock(return_value=_response(204))
        client.get = AsyncMock(return_value=_response(200, {"approval_policy": policy}))
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_update_fork_pr_approval("owner", "repo", policy)

        client.put.assert_awaited_once_with(ENDPOINT, json={"approval_policy": policy})
        client.get.assert_awaited_once_with(ENDPOINT)
        assert "✅" in result
        assert f"approval_policy (confirmed): {policy}" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad", ["", "all", "ALL_EXTERNAL_CONTRIBUTORS", "none", "first_time"]
    )
    async def test_rejects_invalid_policy_without_calling_api(self, bad):
        client = MagicMock()
        client.put = AsyncMock()
        client.get = AsyncMock()
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_update_fork_pr_approval("owner", "repo", bad)

        assert "❌" in result
        assert "approval_policy must be one of" in result
        for valid in VALID:
            assert valid in result
        client.put.assert_not_called()
        client.get.assert_not_called()
        ctx.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "expected"),
        [(404, "not found"), (403, "Forbidden")],
    )
    async def test_clear_message_and_no_confirm_get_when_put_403_or_404(
        self, status, expected
    ):
        client = MagicMock()
        client.put = AsyncMock(return_value=_response(status))
        client.get = AsyncMock()
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_update_fork_pr_approval(
                "owner", "repo", "all_external_contributors"
            )

        assert "❌" in result
        assert expected in result
        assert "owner/repo" in result
        client.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_generic_put_error_quotes_status_and_body(self):
        client = MagicMock()
        client.put = AsyncMock(return_value=_response(422, text="Unprocessable"))
        client.get = AsyncMock()
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_update_fork_pr_approval(
                "owner", "repo", "first_time_contributors"
            )

        assert "Failed to update fork PR approval policy" in result
        assert "422" in result
        assert "Unprocessable" in result

    @pytest.mark.asyncio
    async def test_reports_real_state_when_confirm_differs(self):
        client = MagicMock()
        client.put = AsyncMock(return_value=_response(204))
        client.get = AsyncMock(
            return_value=_response(200, {"approval_policy": "first_time_contributors"})
        )
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_update_fork_pr_approval(
                "owner", "repo", "all_external_contributors"
            )

        assert "❌" in result
        assert "first_time_contributors" in result
        assert "all_external_contributors" in result

    @pytest.mark.asyncio
    async def test_confirm_get_failure_reported(self):
        client = MagicMock()
        client.put = AsyncMock(return_value=_response(204))
        client.get = AsyncMock(return_value=_response(403, text="nope"))
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.return_value = client
            result = await github_update_fork_pr_approval(
                "owner", "repo", "all_external_contributors"
            )

        assert "❌" in result
        assert "confirm fork PR approval policy" in result
        assert "403" in result

    @pytest.mark.asyncio
    async def test_auth_and_connection_errors_reported(self):
        with patch(CTX) as ctx:
            ctx.return_value.__aenter__.side_effect = ValueError("token missing")
            auth = await github_update_fork_pr_approval(
                "owner", "repo", "first_time_contributors"
            )
            ctx.return_value.__aenter__.side_effect = ConnectionError("timeout")
            conn = await github_update_fork_pr_approval(
                "owner", "repo", "first_time_contributors"
            )

        assert "token missing" in auth
        assert "Network connection failed" in conn


class TestRegistryExposure:
    def test_tools_registered_in_github_domain_with_mutating_marker(self):
        registry = GitLeanInterface(MagicMock(), MagicMock(), MagicMock()).tool_registry

        get_tool = registry["github_get_fork_pr_approval"]
        upd_tool = registry["github_update_fork_pr_approval"]

        assert get_tool.domain == "github"
        assert upd_tool.domain == "github"
        assert upd_tool.description.startswith("MUTATING:")
        assert not get_tool.description.startswith("MUTATING:")
        assert {"repo_owner", "repo_name"} <= set(upd_tool.schema["properties"])
        assert "approval_policy" in upd_tool.schema["required"]
