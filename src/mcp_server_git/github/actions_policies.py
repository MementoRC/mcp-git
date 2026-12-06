"""Read-only GitHub Actions workflow execution policy tools (#363)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from mcp_server_git.github._failures import http_failure
from mcp_server_git.github.client import github_client_context
from mcp_server_git.utils.tool_failure import ToolFailure, fail

__all__ = ["github_get_actions_policy", "github_list_actions_policies"]

logger = logging.getLogger(__name__)

API_VERSION = "2026-03-10"
ACCEPT = "application/vnd.github+json"
MAX_PAGES = 10
_PER_PAGE = 100
LIST_TIMEOUT_S = 60.0
ALLOW_LIST_CAVEAT = (
    "note: restrict_action_events appears to be an allow-list and may block "
    "other events for matched workflows; verify before relying on it."
)


def _target(
    repo_owner: str | None, repo_name: str | None, org: str | None
) -> tuple[str, str] | ToolFailure:
    """Return (base endpoint, display label), or a failure for an invalid target."""
    has_repo = bool(repo_owner) or bool(repo_name)
    if has_repo and org:
        return fail("❌ Provide either repo_owner+repo_name or org, not both")
    if org:
        return f"/orgs/{org}/actions/policies", f"org {org}"
    if repo_owner and repo_name:
        return (
            f"/repos/{repo_owner}/{repo_name}/actions/policies",
            f"{repo_owner}/{repo_name}",
        )
    if has_repo:
        return fail("❌ Both repo_owner and repo_name are required for a repository")
    return fail("❌ Provide either repo_owner+repo_name or org")


async def _status_failure(action: str, label: str, response: Any) -> ToolFailure | None:
    """Failure for any non-200 status; 403/404 quote the status, no permission guess."""
    if response.status == 200:
        return None
    if response.status in (403, 404):
        try:
            detail = (await response.text()) or ""
        except Exception:
            detail = ""
        suffix = f": {detail}" if detail else ""
        return fail(
            f"❌ Failed to {action} for {label}: HTTP {response.status} "
            f"(not found or access denied){suffix}"
        )
    return await http_failure(action, response)


def _list_summary(value: Any) -> str:
    items = value if isinstance(value, list) else []
    return ",".join(i if isinstance(i, str) else json.dumps(i) for i in items)


def _property_item(item: Any) -> str:
    """Render a repository_property entry as name=[values] source=<src>."""
    if not isinstance(item, dict):
        return item if isinstance(item, str) else json.dumps(item)
    values = item.get("property_values")
    text = f"{item.get('name')}=[{_list_summary(values)}]"
    if item.get("source") is not None:
        text += f" source={item['source']}"
    return text


def _property_list(value: Any) -> str:
    items = value if isinstance(value, list) else []
    return "; ".join(_property_item(i) for i in items)


def _condition_summary(name: str, cond: Any) -> str:
    if not isinstance(cond, dict):
        return f"{name} {cond!r}"
    if "repository_ids" in cond:
        return f"{name} ids=[{_list_summary(cond['repository_ids'])}]"
    render = _property_list if name == "repository_property" else _list_summary
    text = f"{name} +[{render(cond.get('include'))}] -[{render(cond.get('exclude'))}]"
    if cond.get("protected") is not None:
        text += f" protected={str(bool(cond['protected'])).lower()}"
    return text


def _conditions_summary(policy: dict[str, Any]) -> str:
    conditions = policy.get("conditions") or {}
    parts = [_condition_summary(k, v) for k, v in conditions.items()]
    return "; ".join(parts) or "none"


def _rule_summary(rule: dict[str, Any]) -> str:
    rule_type = rule.get("type")
    params = rule.get("parameters") or {}
    if rule_type == "restrict_action_events":
        return f"{rule_type}: {_list_summary(params.get('allowed_events'))}"
    if rule_type == "restrict_actions_actors":
        return f"{rule_type}: {len(params.get('allowed_actors') or [])} actors"
    return f"{rule_type}: {json.dumps(params, separators=(',', ':'))}"


def _rules_summary(policy: dict[str, Any]) -> str:
    return "; ".join(_rule_summary(r) for r in policy.get("rules") or []) or "none"


def _policy_line(policy: dict[str, Any]) -> str:
    return (
        f"{policy.get('id')} {policy.get('name')} "
        f"enforcement={policy.get('enforcement')} "
        f"source_type={policy.get('source_type')} "
        f"rules=[{_rules_summary(policy)}] "
        f"conditions=[{_conditions_summary(policy)}]"
    )


def _actor_line(actor: Any) -> str:
    if not isinstance(actor, dict):
        return f"    actor {actor!r}"
    actor_id = actor.get("actor_id", actor.get("id"))
    actor_type = actor.get("actor_type", actor.get("type"))
    return f"    actor id={actor_id} type={actor_type}"


def _has_events_rule(policy: dict[str, Any]) -> bool:
    return any(
        r.get("type") == "restrict_action_events" for r in policy.get("rules") or []
    )


def _format_policy(policy: dict[str, Any], label: str) -> str:
    lines = [
        f"Actions policy {policy.get('id')} for {label}:",
        f"name: {policy.get('name')}",
        f"node_id: {policy.get('node_id')}",
        f"enforcement: {policy.get('enforcement')}",
        f"source_type: {policy.get('source_type')}",
        f"source: {policy.get('source')}",
        f"created_at: {policy.get('created_at')}",
        f"updated_at: {policy.get('updated_at')}",
        "conditions:",
    ]
    conditions = policy.get("conditions") or {}
    lines += [f"  {_condition_summary(k, v)}" for k, v in conditions.items()]
    lines.append("rules:")
    for rule in policy.get("rules") or []:
        lines.append(f"  {_rule_summary(rule)}")
        params = rule.get("parameters") or {}
        for actor in params.get("allowed_actors") or []:
            lines.append(_actor_line(actor))
    if _has_events_rule(policy):
        lines.append(ALLOW_LIST_CAVEAT)
    return "\n".join(lines)


def _page_outcome(
    items: list[dict[str, Any]], batch: list[Any], total: Any, label: str
) -> list[dict[str, Any]] | ToolFailure | None:
    """items when complete, a failure when stuck short of total, else None (go on)."""
    if not isinstance(total, int):
        return items if len(batch) < _PER_PAGE else None
    if len(items) >= total:
        return items
    if not batch:
        return fail(
            f"❌ Actions policies incomplete: got {len(items)} of {total} "
            f"for {label}; refusing to report a partial list."
        )
    return None


async def _fetch_all(
    client: Any, endpoint: str, label: str, has_parents: bool
) -> list[dict[str, Any]] | ToolFailure:
    """Every page of policies, or a failure; fails loudly past MAX_PAGES."""
    items: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        response = await client.get(
            endpoint,
            params={
                "per_page": _PER_PAGE,
                "page": page,
                "has_parents": str(has_parents).lower(),
            },
            accept=ACCEPT,
            api_version=API_VERSION,
        )
        failure = await _status_failure("list Actions policies", label, response)
        if failure:
            return failure
        data = await response.json()
        batch = data.get("policies") if isinstance(data, dict) else None
        if not isinstance(batch, list):
            return fail(f"❌ Unexpected response shape from {endpoint}: no policies")
        items.extend(batch)
        done = _page_outcome(items, batch, data.get("total_count"), label)
        if done is not None:
            return done
    return fail(f"❌ Actions policies exceed {MAX_PAGES} pages; refusing to truncate.")


async def github_list_actions_policies(
    repo_owner: str | None = None,
    repo_name: str | None = None,
    org: str | None = None,
    has_parents: bool = True,
) -> str:
    """Read-only: list Actions workflow execution policies for a repo or org."""
    target = _target(repo_owner, repo_name, org)
    if isinstance(target, ToolFailure):
        return target
    endpoint, label = target
    try:
        async with github_client_context() as client:
            policies = await asyncio.wait_for(
                _fetch_all(client, endpoint, label, has_parents), LIST_TIMEOUT_S
            )
    except TimeoutError:
        return fail(
            f"❌ Listing Actions policies for {label} timed out "
            f"after {LIST_TIMEOUT_S:.0f}s"
        )
    except ValueError as auth_error:
        return fail(f"❌ {auth_error}")
    except ConnectionError as conn_error:
        return fail(f"❌ Network connection failed: {conn_error}")
    except Exception as e:
        logger.error(f"Error listing Actions policies: {e}", exc_info=True)
        return fail(f"❌ Error listing Actions policies: {e}")
    if isinstance(policies, ToolFailure):
        return policies
    header = f"{len(policies)} policies for {label}"
    lines = [header, *(_policy_line(p) for p in policies)]
    if any(_has_events_rule(p) for p in policies):
        lines.append(ALLOW_LIST_CAVEAT)
    return "\n".join(lines)


async def github_get_actions_policy(
    policy_id: int,
    repo_owner: str | None = None,
    repo_name: str | None = None,
    org: str | None = None,
) -> str:
    """Read-only: get one Actions workflow execution policy with all details."""
    target = _target(repo_owner, repo_name, org)
    if isinstance(target, ToolFailure):
        return target
    endpoint, label = target
    try:
        async with github_client_context() as client:
            response = await client.get(
                f"{endpoint}/{policy_id}", accept=ACCEPT, api_version=API_VERSION
            )
            failure = await _status_failure(
                f"get Actions policy {policy_id}", label, response
            )
            if failure:
                return failure
            data = await response.json()
    except ValueError as auth_error:
        return fail(f"❌ {auth_error}")
    except ConnectionError as conn_error:
        return fail(f"❌ Network connection failed: {conn_error}")
    except Exception as e:
        logger.error(f"Error getting Actions policy: {e}", exc_info=True)
        return fail(f"❌ Error getting Actions policy: {e}")
    if not isinstance(data, dict):
        return fail(f"❌ Unexpected response for policy {policy_id} on {label}")
    return _format_policy(data, label)
