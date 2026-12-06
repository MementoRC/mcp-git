"""GitHub Actions fork pull request contributor approval policy operations."""

from __future__ import annotations

import logging
from typing import Any

from mcp_server_git.github._failures import http_failure
from mcp_server_git.github.client import github_client_context
from mcp_server_git.utils.tool_failure import ToolFailure, fail

logger = logging.getLogger(__name__)

FORK_PR_APPROVAL_POLICIES = (
    "first_time_contributors_new_to_github",
    "first_time_contributors",
    "all_external_contributors",
)

_UNCONFIRMED = "Update accepted (PUT 204) but could not be confirmed"


def _endpoint(repo_owner: str, repo_name: str) -> str:
    return f"/repos/{repo_owner}/{repo_name}/actions/permissions/fork-pr-contributor-approval"


def _fork_pr_forbidden_or_missing(
    action: str, repo_owner: str, repo_name: str, status: int, prefix: str = ""
) -> ToolFailure | None:
    """Return a ToolFailure for 403/404 on the approval endpoint, else None."""
    if status == 404:
        return fail(
            f"❌ {prefix}Repository {repo_owner}/{repo_name} not found, or the token "
            f"lacks access to its Actions settings (cannot {action})"
        )
    if status == 403:
        return fail(
            f"❌ {prefix}Forbidden: the token lacks admin/Actions-settings permission "
            f"on {repo_owner}/{repo_name} (cannot {action})"
        )
    return None


async def github_get_fork_pr_approval(
    repo_owner: str,
    repo_name: str,
) -> str:
    """Get the fork pull request contributor approval policy for a repository."""
    logger.debug(f"🔍 Getting fork PR approval policy for {repo_owner}/{repo_name}")

    try:
        async with github_client_context() as client:
            response = await client.get(_endpoint(repo_owner, repo_name))

            message = _fork_pr_forbidden_or_missing(
                "get fork PR approval policy", repo_owner, repo_name, response.status
            )
            if message:
                return message
            if response.status != 200:
                return await http_failure("get fork PR approval policy", response)

            data = await response.json()
            return (
                f"Fork PR contributor approval for {repo_owner}/{repo_name}:\n"
                f"approval_policy: {data.get('approval_policy', 'N/A')}"
            )

    except ValueError as auth_error:
        logger.error(f"Authentication error getting fork PR approval: {auth_error}")
        return fail(f"❌ {str(auth_error)}")
    except ConnectionError as conn_error:
        logger.error(f"Connection error getting fork PR approval: {conn_error}")
        return fail(f"❌ Network connection failed: {str(conn_error)}")
    except Exception as e:
        logger.error(f"Unexpected error getting fork PR approval: {e}", exc_info=True)
        return fail(f"❌ Error getting fork PR approval policy: {str(e)}")


async def _confirm_fork_pr_policy(
    client: Any, repo_owner: str, repo_name: str, expected: str
) -> ToolFailure | None:
    """Re-read the policy after a PUT; return a ToolFailure unless it equals expected."""
    repo = f"{repo_owner}/{repo_name}"
    try:
        confirm = await client.get(_endpoint(repo_owner, repo_name))
        message = _fork_pr_forbidden_or_missing(
            "confirm fork PR approval policy",
            repo_owner,
            repo_name,
            confirm.status,
            prefix=f"{_UNCONFIRMED}: ",
        )
        if message:
            return message
        if confirm.status != 200:
            return fail(
                f"❌ {_UNCONFIRMED}: confirm GET returned status "
                f"{confirm.status} for {repo}"
            )
        data = await confirm.json()
    except Exception as e:
        logger.error(f"Error confirming fork PR approval: {e}", exc_info=True)
        return fail(f"❌ {_UNCONFIRMED}: confirm GET failed for {repo}: {e}")

    confirmed = data.get("approval_policy") if isinstance(data, dict) else None
    if confirmed != expected:
        return fail(
            f"❌ Update accepted but confirmed policy is {confirmed!r}, "
            f"expected {expected!r} for {repo}"
        )
    return None


async def github_update_fork_pr_approval(
    repo_owner: str,
    repo_name: str,
    approval_policy: str,
) -> str:
    """Set the fork PR contributor approval policy, then re-read the real state."""
    logger.debug(f"🚀 Updating fork PR approval policy for {repo_owner}/{repo_name}")

    if approval_policy not in FORK_PR_APPROVAL_POLICIES:
        return fail(
            "❌ approval_policy must be one of: "
            + ", ".join(FORK_PR_APPROVAL_POLICIES)
            + f" (got {approval_policy!r})"
        )

    try:
        async with github_client_context() as client:
            response = await client.put(
                _endpoint(repo_owner, repo_name),
                json={"approval_policy": approval_policy},
            )

            message = _fork_pr_forbidden_or_missing(
                "update fork PR approval policy", repo_owner, repo_name, response.status
            )
            if message:
                return message
            if response.status not in [200, 204]:
                return await http_failure("update fork PR approval policy", response)

            failure = await _confirm_fork_pr_policy(
                client, repo_owner, repo_name, approval_policy
            )
            if failure:
                return failure

            logger.info("Successfully updated fork PR approval policy")
            return (
                f"✅ Updated fork PR contributor approval for {repo_owner}/{repo_name}\n"
                f"approval_policy (confirmed): {approval_policy}"
            )

    except ValueError as auth_error:
        logger.error(f"Authentication error updating fork PR approval: {auth_error}")
        return fail(f"❌ {str(auth_error)}")
    except ConnectionError as conn_error:
        logger.error(f"Connection error updating fork PR approval: {conn_error}")
        return fail(f"❌ Network connection failed: {str(conn_error)}")
    except Exception as e:
        logger.error(f"Unexpected error updating fork PR approval: {e}", exc_info=True)
        return fail(f"❌ Error updating fork PR approval policy: {str(e)}")
