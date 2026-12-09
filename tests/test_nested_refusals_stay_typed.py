"""Nested tool calls keep an IdentityRefused typed, not aggregated or textified (#366)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from mcp_server_git.github import issue_search, run_failed_logs
from mcp_server_git.identity.refusal import NO_AGENT_IDENTITY, IdentityRefused
from mcp_server_git.utils.tool_failure import ToolFailure


def _refusal() -> IdentityRefused:
    return IdentityRefused(NO_AGENT_IDENTITY, "acme/widget", None, "no identity")


def test_bulk_update_returns_refusal_unchanged_when_nested_update_refused() -> None:
    nested = AsyncMock(return_value=_refusal().as_failure())

    with patch.object(issue_search, "github_update_issue", nested):
        result = asyncio.run(
            issue_search.github_bulk_update_issues(
                "acme", "widget", [1, 2], labels=["x"]
            )
        )

    assert isinstance(result, ToolFailure)
    assert str(result).startswith(NO_AGENT_IDENTITY)
    assert nested.await_count == 1


def test_job_log_tail_raises_refusal_when_nested_job_logs_refused() -> None:
    nested = AsyncMock(return_value=_refusal().as_failure())

    with patch.object(run_failed_logs, "github_get_job_logs", nested):
        with pytest.raises(IdentityRefused) as refused:
            asyncio.run(run_failed_logs._job_log_tail("acme", "widget", {"id": 7}))

    assert refused.value.code == NO_AGENT_IDENTITY
