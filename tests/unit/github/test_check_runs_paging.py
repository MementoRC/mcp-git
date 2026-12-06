"""Check-run listings follow pagination instead of dropping runs past 30 (#360).

Only the HTTP boundary is faked: a client that serves check runs sliced by the
``per_page``/``page`` query params, like GitHub does.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from mcp_server_git.github import ci_logs
from mcp_server_git.github.api import github_rerun_failed_pr_checks
from mcp_server_git.github.check_runs_paging import MAX_PAGES, fetch_check_runs
from mcp_server_git.github.pr import (
    github_get_failing_jobs,
    github_get_pr_checks,
    github_get_pr_status,
)
from mcp_server_git.utils.tool_failure import ToolFailure

from ._actions_fakes import FakeResponse

_SHA = "abcdef1234567"


def _run(i: int, conclusion: str = "success", name: str | None = None) -> dict:
    return {
        "id": i,
        "name": name or f"run-{i}",
        "status": "completed",
        "conclusion": conclusion,
        "app": {"slug": "azure-pipelines"},
        "details_url": "https://x",
    }


def _job(i: int, conclusion: str = "success", name: str | None = None) -> dict:
    return {
        "id": i,
        "name": name or f"job-{i}",
        "status": "completed",
        "conclusion": conclusion,
        "html_url": f"https://j/{i}",
    }


class PagedClient:
    """Serves check runs and jobs sliced by page, honoring ``page_cap``."""

    def __init__(self, runs=(), jobs=(), page_cap=100):
        self.runs = list(runs)
        self.jobs = list(jobs)
        self.page_cap = page_cap
        self.calls: list[tuple[str, dict]] = []

    async def get(self, endpoint, **kwargs):
        params = kwargs.get("params") or {}
        self.calls.append((endpoint, params))
        if "/pulls/" in endpoint:
            return FakeResponse(200, {"head": {"sha": _SHA}, "state": "open"})
        if endpoint.endswith("/check-runs"):
            return self._page("check_runs", self.runs, params)
        if endpoint.endswith("/jobs"):
            return self._page("jobs", self.jobs, params)
        return FakeResponse(404)

    def _page(self, key, items, params):
        size = min(params["per_page"], self.page_cap)
        start = (params["page"] - 1) * size
        body = {"total_count": len(items), key: items[start : start + size]}
        return FakeResponse(200, body)

    def pages_for(self, suffix):
        return [p["page"] for ep, p in self.calls if ep.endswith(suffix)]


async def _tool(op, client, *args, **kwargs):
    with patch("mcp_server_git.github.pr.github_client_context") as ctx:
        ctx.return_value.__aenter__.return_value = client
        return await op("o", "r", *args, **kwargs)


def _runs(count: int) -> list[dict]:
    return [_run(i) for i in range(count)]


# --------------------------------------------------------------------------
# fetch_check_runs
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_check_runs_returns_page_two_run_when_31_runs_span_two_pages():
    client = PagedClient(_runs(31), page_cap=30)

    runs = await fetch_check_runs(client, "o", "r", _SHA)

    assert len(runs) == 31
    assert runs[-1]["name"] == "run-30"
    assert client.pages_for("/check-runs") == [1, 2]


@pytest.mark.asyncio
async def test_fetch_check_runs_stops_after_one_page_when_exactly_100_runs():
    client = PagedClient(_runs(100))

    runs = await fetch_check_runs(client, "o", "r", _SHA)

    assert len(runs) == 100
    assert client.pages_for("/check-runs") == [1]


@pytest.mark.asyncio
async def test_fetch_check_runs_follows_second_page_when_101_runs():
    client = PagedClient(_runs(101))

    runs = await fetch_check_runs(client, "o", "r", _SHA)

    assert [r["id"] for r in runs] == list(range(101))
    assert client.pages_for("/check-runs") == [1, 2]


@pytest.mark.asyncio
async def test_fetch_check_runs_succeeds_when_exactly_max_pages_of_runs():
    client = PagedClient(_runs(MAX_PAGES * 100))

    runs = await fetch_check_runs(client, "o", "r", _SHA)

    assert len(runs) == MAX_PAGES * 100
    assert client.pages_for("/check-runs") == list(range(1, MAX_PAGES + 1))


@pytest.mark.asyncio
async def test_fetch_check_runs_fails_loudly_when_more_than_max_pages_of_runs():
    client = PagedClient(_runs(MAX_PAGES * 100 + 1))

    result = await fetch_check_runs(client, "o", "r", _SHA)

    assert isinstance(result, ToolFailure)
    assert f"exceed {MAX_PAGES} pages" in result
    assert "truncated" in result


@pytest.mark.asyncio
async def test_fetch_check_runs_returns_empty_list_when_no_runs():
    client = PagedClient([])

    assert await fetch_check_runs(client, "o", "r", _SHA) == []


@pytest.mark.asyncio
async def test_fetch_check_runs_passes_filters_on_every_page_when_status_given():
    client = PagedClient(_runs(150))

    await fetch_check_runs(client, "o", "r", _SHA, status="completed")

    assert [p["status"] for _, p in client.calls] == ["completed", "completed"]


@pytest.mark.asyncio
async def test_fetch_check_runs_returns_failure_when_http_error():
    class Broken:
        async def get(self, endpoint, **kwargs):
            return FakeResponse(502)

    result = await fetch_check_runs(Broken(), "o", "r", _SHA)

    assert result == "❌ Failed to get check runs: 502 - "


@pytest.mark.asyncio
async def test_fetch_check_runs_includes_body_in_failure_when_rate_limited():
    class Limited:
        async def get(self, endpoint, **kwargs):
            return FakeResponse(403, text="API rate limit exceeded")

    result = await fetch_check_runs(Limited(), "o", "r", _SHA)

    assert isinstance(result, ToolFailure)
    assert "403 - API rate limit exceeded" in result


@pytest.mark.asyncio
async def test_fetch_check_runs_fails_when_empty_page_before_total_count():
    class Shrinking:
        async def get(self, endpoint, **kwargs):
            page = kwargs["params"]["page"]
            batch = _runs(100) if page == 1 else []
            return FakeResponse(200, {"total_count": 150, "check_runs": batch})

    result = await fetch_check_runs(Shrinking(), "o", "r", _SHA)

    assert isinstance(result, ToolFailure)
    assert "collected 100 of 150" in result


@pytest.mark.asyncio
async def test_fetch_check_runs_fails_when_shifted_page_repeats_a_run():
    class Shifted:
        async def get(self, endpoint, **kwargs):
            page = kwargs["params"]["page"]
            # page 2 repeats run 99 (a run was inserted ahead), omits run 100
            batch = {1: _runs(100), 2: [_run(99)] + [_run(i) for i in range(101, 150)]}
            return FakeResponse(
                200, {"total_count": 150, "check_runs": batch.get(page, [])}
            )

    result = await fetch_check_runs(Shifted(), "o", "r", _SHA)

    assert isinstance(result, ToolFailure)
    assert "retry" in result


# --------------------------------------------------------------------------
# tools built on it
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_github_get_pr_checks_lists_run_from_page_two_when_101_runs():
    runs = _runs(100) + [_run(100, name="Branch Policy")]

    result = await _tool(github_get_pr_checks, PagedClient(runs), 5)

    assert "Branch Policy" in result
    assert "101 check runs" in result


@pytest.mark.asyncio
async def test_github_get_pr_checks_counts_filtered_runs_when_conclusion_given():
    runs = [_run(0, "failure"), _run(1), _run(2)]

    result = await _tool(
        github_get_pr_checks, PagedClient(runs), 5, conclusion="failure"
    )

    assert "1 check runs" in result
    assert "3 check runs" not in result


@pytest.mark.asyncio
async def test_github_get_pr_checks_fails_when_more_than_max_pages_of_runs():
    client = PagedClient(_runs(MAX_PAGES * 100 + 1))

    result = await _tool(github_get_pr_checks, client, 5)

    assert isinstance(result, ToolFailure)
    assert "refusing to return a truncated list" in result


@pytest.mark.asyncio
async def test_github_get_pr_status_lists_run_from_page_two_when_101_runs():
    runs = _runs(100) + [_run(100, name="Branch Policy")]

    result = await _tool(github_get_pr_status, PagedClient(runs), 5)

    assert "Branch Policy" in result
    assert "Check Runs (101 check runs):" in result


@pytest.mark.asyncio
async def test_github_get_pr_status_fails_when_more_than_max_pages_of_runs():
    client = PagedClient(_runs(MAX_PAGES * 100 + 1))

    result = await _tool(github_get_pr_status, client, 5)

    assert isinstance(result, ToolFailure)


@pytest.mark.asyncio
async def test_github_get_failing_jobs_finds_failure_on_page_two_when_101_runs():
    runs = _runs(100) + [_run(100, "failure", "late-fail")]

    result = await _tool(
        github_get_failing_jobs, PagedClient(runs), 5, include_annotations=False
    )

    assert "late-fail" in result


@pytest.mark.asyncio
async def test_github_rerun_failed_pr_checks_fails_when_more_than_max_pages_of_runs():
    client = PagedClient(_runs(MAX_PAGES * 100 + 1))

    with patch("mcp_server_git.github.workflow_actions.github_client_context") as ctx:
        ctx.return_value.__aenter__.return_value = client
        result = await github_rerun_failed_pr_checks("o", "r", 4)

    assert isinstance(result, ToolFailure)
    assert "exceed" in result


# --------------------------------------------------------------------------
# jobs of a failed workflow run (ci_logs)
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_attach_failure_details_lists_failed_job_from_page_two_when_101_jobs():
    jobs = [_job(i) for i in range(100)] + [_job(100, "failure", "late-fail")]
    client = PagedClient(jobs=jobs)
    result: dict = {}

    await ci_logs._attach_failure_details(client, result, "o", "r", 7)

    assert [j["name"] for j in result["failed_jobs"]] == ["late-fail"]
    assert client.pages_for("/jobs") == [1, 2]


@pytest.mark.asyncio
async def test_attach_failure_details_flags_incomplete_when_job_pages_exceed_cap():
    jobs = [_job(i) for i in range(2000)] + [_job(2000, "failure", "late-fail")]
    result: dict = {}

    await ci_logs._attach_failure_details(PagedClient(jobs=jobs), result, "o", "r", 7)

    assert result["jobs_listing_incomplete"] is True
    assert result["failed_jobs"] == []


@pytest.mark.asyncio
async def test_attach_failure_details_keeps_fetched_jobs_when_later_page_errors():
    class FailsOnPageTwo(PagedClient):
        async def get(self, endpoint, **kwargs):
            if kwargs["params"]["page"] == 2:
                return FakeResponse(502)
            return await super().get(endpoint, **kwargs)

    jobs = [_job(0, "failure", "early-fail")] + [_job(i) for i in range(1, 150)]
    result: dict = {}

    await ci_logs._attach_failure_details(
        FailsOnPageTwo(jobs=jobs), result, "o", "r", 7
    )

    assert result["jobs_listing_incomplete"] is True
    assert [j["name"] for j in result["failed_jobs"]] == ["early-fail"]
