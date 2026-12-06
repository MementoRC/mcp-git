"""GitHub Actions workflow listing and status operations."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime

from mcp_server_git.github._paging import clamp_paging, invalid_choice
from mcp_server_git.github._payload import login_of
from mcp_server_git.github.check_markers import conclusion_marker
from mcp_server_git.github.client import github_client_context
from mcp_server_git.github.run_failed_logs import failed_job_logs_lines
from mcp_server_git.github.run_jobs import list_run_jobs
from mcp_server_git.utils.tool_failure import fail

from .ci_logs import *  # noqa: F401,F403

logger = logging.getLogger(__name__)

_RUN_STATUSES = ("queued", "in_progress", "completed")
_RUN_CONCLUSIONS = (
    "success",
    "failure",
    "neutral",
    "cancelled",
    "timed_out",
    "action_required",
    "stale",
)


def _job_status_emoji(job: dict) -> str:
    """Status glyph for a job line inside a workflow-run report."""
    return {
        "completed": conclusion_marker(job.get("conclusion")),
        "in_progress": "🔄",
        "queued": "⏳",
    }.get(job["status"], "❓")


def _job_lines(job: dict) -> list[str]:
    """Report lines for one job: name, id, url, status and conclusion."""
    lines = [f"  {_job_status_emoji(job)} {job['name']}"]
    if job.get("id") is not None:
        lines.append(f"    ID: {job['id']}")
    if job.get("html_url"):
        lines.append(f"    URL: {job['html_url']}")
    lines.append(f"    Status: {job['status']}")
    if job.get("conclusion"):
        lines.append(f"    Conclusion: {job['conclusion']}")
    return lines


async def github_get_workflow_run(
    repo_owner: str, repo_name: str, run_id: int, include_logs: bool = False
) -> str:
    """Get detailed workflow run information, including each job's id and URL.

    Args:
        repo_owner: Repository owner/organization
        repo_name: Repository name
        run_id: The workflow run ID
        include_logs: If True, append the last 100 log lines of every job whose
            conclusion is "failure" (total size capped). A job whose log cannot
            be fetched gets a one-line note instead; the rest are still
            returned. When no job failed, a single line says so.

    Returns:
        Run summary followed by a Jobs list; each job shows its name, ID, URL,
        status and conclusion. The ID can be passed to github_get_job_logs.
    """
    try:
        async with github_client_context() as client:
            # Get workflow run details
            run_response = await client.get(
                f"/repos/{repo_owner}/{repo_name}/actions/runs/{run_id}"
            )
            if run_response.status != 200:
                return fail(
                    f"❌ Failed to get workflow run #{run_id}: {run_response.status}"
                )

            run_data = await run_response.json()

            output = [f"Workflow Run #{run_id}:\n"]
            output.append(f"Name: {run_data.get('name', 'N/A')}")
            output.append(f"Status: {run_data.get('status', 'N/A')}")
            output.append(f"Conclusion: {run_data.get('conclusion', 'N/A')}")
            output.append(f"Branch: {run_data.get('head_branch', 'N/A')}")
            output.append(f"Commit: {run_data.get('head_sha', 'N/A')[:8]}")
            output.append(f"Started: {run_data.get('created_at', 'N/A')}")
            output.append(f"Updated: {run_data.get('updated_at', 'N/A')}")

            if run_data.get("html_url"):
                output.append(f"URL: {run_data['html_url']}")

            # Get jobs if available
            jobs, bad_response = await list_run_jobs(
                client, repo_owner, repo_name, run_id
            )
            if jobs:
                output.append("\nJobs:")
                for job in jobs:
                    output.extend(_job_lines(job))
                if bad_response is not None:
                    output.append("⚠️ Job list incomplete; later jobs are not shown.")
                if include_logs:
                    output.extend(
                        await failed_job_logs_lines(repo_owner, repo_name, jobs)
                    )

            return "\n".join(output)

    except ValueError as auth_error:
        logger.error(f"Authentication error getting workflow run: {auth_error}")
        return fail(f"❌ {str(auth_error)}")
    except ConnectionError as conn_error:
        logger.error(f"Connection error getting workflow run: {conn_error}")
        return fail(f"❌ Network connection failed: {str(conn_error)}")
    except Exception as e:
        logger.error(
            f"Unexpected error getting workflow run #{run_id}: {e}", exc_info=True
        )
        return fail(f"❌ Error getting workflow run: {str(e)}")


def _build_run_params(
    per_page: int,
    page: int,
    actor: str | None,
    branch: str | None,
    event: str | None,
    status: str | None,
    conclusion: str | None,
    created: str | None,
    exclude_pull_requests: bool,
    check_suite_id: int | None,
    head_sha: str | None,
) -> dict[str, str | int | bool]:
    """Build the query parameters (paging clamped), dropping falsy filters."""
    per_page, page = clamp_paging(per_page, page)
    params: dict[str, str | int | bool] = {"per_page": per_page, "page": page}
    candidates: dict[str, str | int | None] = {
        "actor": actor,
        "branch": branch,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "created": created,
        "exclude_pull_requests": "true" if exclude_pull_requests else None,
        "check_suite_id": check_suite_id,
        "head_sha": head_sha,
    }
    params.update({key: value for key, value in candidates.items() if value})
    return params


def _runs_endpoint(repo_owner: str, repo_name: str, workflow_id: str | None) -> str:
    """Workflow-specific or repository-wide runs endpoint."""
    if workflow_id:
        logger.debug(f"📡 Fetching workflow-specific runs: {workflow_id}")
        return f"/repos/{repo_owner}/{repo_name}/actions/workflows/{workflow_id}/runs"
    logger.debug("📡 Fetching all repository workflow runs")
    return f"/repos/{repo_owner}/{repo_name}/actions/runs"


async def _check_runs_response(
    response, workflow_id: str | None, repo_owner: str, repo_name: str
) -> str | None:
    """Translate a bad runs-list HTTP response into a user-facing error."""
    if response.status == 401:
        response_text = await response.text()
        logger.error(f"🔒 GitHub API authentication failed (401): {response_text}")
        return fail(
            "❌ GitHub API authentication failed: Verify your GITHUB_TOKEN has Actions read permissions"
        )
    if response.status == 404:
        if workflow_id:
            return fail(
                f"❌ Workflow '{workflow_id}' not found in {repo_owner}/{repo_name}. Check workflow file name or ID."
            )
        return fail(
            f"❌ Repository {repo_owner}/{repo_name} not found or Actions not enabled"
        )
    if response.status != 200:
        response_text = await response.text()
        logger.error(f"❌ GitHub API error {response.status}: {response_text}")
        return fail(
            f"❌ Failed to list workflow runs: {response.status} - {response_text}"
        )
    return None


def _no_runs_message(repo_owner: str, repo_name: str, params: dict) -> str:
    """Message for an empty result, naming any filters that were applied."""
    filter_desc = (
        f" (filtered by: {', '.join(f'{k}={v}' for k, v in params.items() if k not in ['per_page', 'page'])})"
        if len(params) > 2
        else ""
    )
    return f"No workflow runs found for {repo_owner}/{repo_name}{filter_desc}"


def _runs_header(
    repo_owner: str,
    repo_name: str,
    workflow_id: str | None,
    actor: str | None,
    branch: str | None,
    event: str | None,
    status: str | None,
    conclusion: str | None,
) -> str:
    """Header line naming the repository and the filters the caller passed."""
    labelled = (
        ("workflow", workflow_id),
        ("actor", actor),
        ("branch", branch),
        ("event", event),
        ("status", status),
        ("conclusion", conclusion),
    )
    filter_info = [f"{label}: {value}" for label, value in labelled if value]
    header = f"Workflow Runs for {repo_owner}/{repo_name}"
    if filter_info:
        header += f" ({', '.join(filter_info)})"
    return f"{header}:\n"


def _status_summary_line(runs: list[dict]) -> str | None:
    """Per-status counts, only worth showing when more than one status exists."""
    status_counts = Counter(run.get("status", "unknown") for run in runs)
    if len(status_counts) <= 1:
        return None
    summary = ", ".join(f"{status}: {count}" for status, count in status_counts.items())
    return f"Status summary: {summary}\n"


def _run_duration(run: dict) -> str | None:
    """Duration of a completed run, or None when absent or unparseable."""
    if not (
        run.get("status") == "completed"
        and run.get("created_at")
        and run.get("updated_at")
    ):
        return None
    try:
        start = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
        return str(end - start)
    except Exception:
        return None  # Skip duration calculation if parsing fails


def _format_run(run: dict) -> list[str]:
    """Render one workflow run as output lines, ending with a blank line."""
    status_emoji = {
        "completed": conclusion_marker(run.get("conclusion")),
        "in_progress": "🔄",
        "queued": "⏳",
        "requested": "📋",
        "waiting": "⏸️",
    }.get(run.get("status") or "", "❓")

    status_text = run.get("status", "unknown")
    if run.get("conclusion"):
        status_text += f" ({run['conclusion']})"

    lines = [
        f"{status_emoji} {run.get('name', 'Unknown Workflow')} #{run.get('run_number', '?')}",
        f"   ID: {run.get('id', 'N/A')}",
        f"   Status: {status_text}",
        f"   Branch: {run.get('head_branch', 'N/A')}",
        f"   Commit: {run.get('head_sha', 'N/A')[:8]}...",
        f"   Actor: {login_of(run, 'actor')}",
        f"   Event: {run.get('event', 'N/A')}",
    ]

    created_at = run.get("created_at", "N/A")
    updated_at = run.get("updated_at", "N/A")
    if created_at != "N/A":
        lines.append(f"   Started: {created_at}")
    if updated_at != "N/A" and updated_at != created_at:
        lines.append(f"   Updated: {updated_at}")

    duration = _run_duration(run)
    if duration is not None:
        lines.append(f"   Duration: {duration}")
    if run.get("html_url"):
        lines.append(f"   URL: {run['html_url']}")

    lines.append("")
    return lines


def _runs_overview_lines(runs: list[dict], total_count: int, page: int) -> list[str]:
    """Paging notice and status summary shown above the run list."""
    lines = []
    if total_count > len(runs):
        lines.append(f"Showing {len(runs)} of {total_count} total runs (page {page})\n")
    summary = _status_summary_line(runs)
    if summary is not None:
        lines.append(summary)
    return lines


def _pagination_footer(
    runs: list[dict], total_count: int, page: int, per_page: int
) -> list[str]:
    """Footer pointing at further pages; empty when everything is shown.

    ``per_page`` must be the clamped value that was sent to the API.
    """
    if total_count <= len(runs):
        return []
    max_page = (total_count + per_page - 1) // per_page
    return [f"📄 Page {page} of {max_page} (use page parameter to see more)"]


async def github_list_workflow_runs(
    repo_owner: str,
    repo_name: str,
    workflow_id: str | None = None,
    actor: str | None = None,
    branch: str | None = None,
    event: str | None = None,
    status: str | None = None,
    conclusion: str | None = None,
    per_page: int = 30,
    page: int = 1,
    created: str | None = None,
    exclude_pull_requests: bool = False,
    check_suite_id: int | None = None,
    head_sha: str | None = None,
) -> str:
    """List workflow runs for a repository with comprehensive filtering options.

    This provides essential CI/CD monitoring capabilities for GitHub Actions workflows.

    Args:
        repo_owner: Repository owner/organization
        repo_name: Repository name
        workflow_id: Filter by specific workflow ID or filename (e.g., "ci.yml")
        actor: Filter by GitHub username who triggered the run
        branch: Filter by branch name
        event: Filter by event type (push, pull_request, schedule, etc.)
        status: Filter by run status (queued, in_progress, completed)
        conclusion: Filter by conclusion (success, failure, neutral, cancelled, timed_out, action_required, stale)
        per_page: Number of results per page (1-100, default: 30)
        page: Page number to retrieve (default: 1)
        created: Filter by creation date (ISO 8601 format or relative like >2023-01-01)
        exclude_pull_requests: If true, exclude workflow runs triggered by pull requests
        check_suite_id: Filter by specific check suite ID
        head_sha: Filter by specific commit SHA

    Returns:
        Formatted string with workflow run information including status, conclusion,
        timing, and links for CI/CD monitoring and debugging.
    """
    logger.debug(f"🔍 Listing workflow runs for {repo_owner}/{repo_name}")

    filter_error = invalid_choice("status", status, _RUN_STATUSES) or invalid_choice(
        "conclusion", conclusion, _RUN_CONCLUSIONS
    )
    if filter_error:
        return filter_error

    try:
        async with github_client_context() as client:
            params = _build_run_params(
                per_page,
                page,
                actor,
                branch,
                event,
                status,
                conclusion,
                created,
                exclude_pull_requests,
                check_suite_id,
                head_sha,
            )
            page = int(params["page"])
            endpoint = _runs_endpoint(repo_owner, repo_name, workflow_id)
            logger.debug(f"📡 Making API call to {endpoint} with params: {params}")

            response = await client.get(endpoint, params=params)
            logger.debug(f"📨 GitHub API response status: {response.status}")

            error = await _check_runs_response(
                response, workflow_id, repo_owner, repo_name
            )
            if error is not None:
                return error

            data = await response.json()
            workflow_runs = data.get("workflow_runs", [])
            if not workflow_runs:
                return _no_runs_message(repo_owner, repo_name, params)

            total_count = data.get("total_count", len(workflow_runs))
            output = [
                _runs_header(
                    repo_owner,
                    repo_name,
                    workflow_id,
                    actor,
                    branch,
                    event,
                    status,
                    conclusion,
                )
            ]
            output.extend(_runs_overview_lines(workflow_runs, total_count, page))
            for run in workflow_runs:
                output.extend(_format_run(run))
            output.extend(
                _pagination_footer(
                    workflow_runs, total_count, page, int(params["per_page"])
                )
            )

            return "\n".join(output)

    except ValueError as auth_error:
        logger.error(f"Authentication error listing workflow runs: {auth_error}")
        return fail(f"❌ {str(auth_error)}")
    except ConnectionError as conn_error:
        logger.error(f"Connection error listing workflow runs: {conn_error}")
        return fail(f"❌ Network connection failed: {str(conn_error)}")
    except Exception as e:
        logger.error(f"Unexpected error listing workflow runs: {e}", exc_info=True)
        return fail(f"❌ Error listing workflow runs: {str(e)}")
