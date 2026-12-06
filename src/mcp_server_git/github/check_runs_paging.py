"""Paginated check-run listing for a commit (#360).

GitHub returns 30 check runs per page by default; reading only the first page
silently dropped runs on busy PRs and skewed settle verdicts. Truncation policy:
never silent. Past ``MAX_PAGES`` full pages with runs still missing, fail.
"""

from __future__ import annotations

from typing import Any

from mcp_server_git.github._failures import http_failure
from mcp_server_git.utils.tool_failure import ToolFailure, fail

__all__ = ["MAX_PAGES", "fetch_check_runs", "runs_count_line"]

MAX_PAGES = 10
_PER_PAGE = 100


def runs_count_line(count: int) -> str:
    """Visible total so a truncated list could never pass unnoticed."""
    return f"{count} check runs"


async def fetch_check_runs(
    client: Any, repo_owner: str, repo_name: str, sha: str, **filters: Any
) -> list[dict[str, Any]] | ToolFailure:
    """Every check run of *sha* across pages, or a ready failure.

    Stops once ``total_count`` runs are collected or a page comes back empty
    (a short page ends it only when the response carries no ``total_count``).
    ``filters`` (e.g. ``status``) are sent as query params on every page.
    """
    endpoint = f"/repos/{repo_owner}/{repo_name}/commits/{sha}/check-runs"
    params = {k: v for k, v in filters.items() if v}
    runs: dict[Any, dict[str, Any]] = {}
    for page in range(1, MAX_PAGES + 1):
        response = await client.get(
            endpoint, params={**params, "per_page": _PER_PAGE, "page": page}
        )
        if response.status != 200:
            return await http_failure("get check runs", response)
        data = await response.json()
        batch = data.get("check_runs", [])
        for run in batch:
            # Keyed by id: a page boundary shifted by concurrent changes
            # repeats a run instead of counting it twice.
            runs.setdefault(run.get("id", object()), run)
        total = data.get("total_count")
        if total is not None and len(runs) >= total:
            return list(runs.values())
        if not batch or (total is None and len(batch) < _PER_PAGE):
            if total is not None:
                return fail(
                    f"❌ Check runs listing inconsistent: collected {len(runs)} "
                    f"of {total}; the list changed while paging, retry."
                )
            return list(runs.values())
    return fail(
        f"❌ Check runs exceed {MAX_PAGES} pages of {_PER_PAGE}; "
        "refusing to return a truncated list."
    )
