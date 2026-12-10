"""Read-only ruleset insights: rule suites (bypass and merge audit)."""

from __future__ import annotations

from typing import Any

from mcp_server_git.github._failures import http_failure
from mcp_server_git.github._tool import github_tool
from mcp_server_git.github.client import github_client_context
from mcp_server_git.utils.tool_failure import ToolFailure, fail

__all__ = ["github_get_rule_suite", "github_list_rule_suites"]

SCAN_PAGES = 5
SCAN_PER_PAGE = 100
DETAILS_MAX = 300
SHA_WIDTH = 12


def _short(sha: Any) -> str:
    return str(sha or "-")[:SHA_WIDTH]


def _suite_line(suite: dict[str, Any]) -> str:
    return (
        f"{suite.get('id')} {suite.get('actor_name')} "
        f"{_short(suite.get('before_sha'))}..{_short(suite.get('after_sha'))} "
        f"{suite.get('ref')} result={suite.get('result')} "
        f"evaluation_result={suite.get('evaluation_result')} "
        f"pushed_at={suite.get('pushed_at')}"
    )


def _rule_line(rule: dict[str, Any]) -> str:
    source = rule.get("rule_source") or {}
    details = str(rule.get("details") or "")[:DETAILS_MAX]
    line = (
        f"  source={source.get('type')}:{source.get('name')}({source.get('id')}) "
        f"type={rule.get('rule_type')} enforcement={rule.get('enforcement')} "
        f"result={rule.get('result')}"
    )
    return f"{line} details={details}" if details else line


def _wanted_sha(after_sha: str | None, head_sha: str | None) -> str | ToolFailure:
    after, head = (after_sha or "").lower(), (head_sha or "").lower()
    if after and head and not (after.startswith(head) or head.startswith(after)):
        return fail("❌ after_sha and head_sha are aliases; pass one of them")
    return max(after, head, key=len)


def _params(**filters: Any) -> dict[str, Any]:
    return {k: v for k, v in filters.items() if v is not None}


async def _page(client: Any, endpoint: str, params: dict[str, Any], what: str) -> Any:
    response = await client.get(endpoint, params=params)
    if response.status != 200:
        return await http_failure(what, response)
    return await response.json()


async def _scan(
    client: Any, endpoint: str, params: dict[str, Any], sha: str
) -> list[dict[str, Any]] | ToolFailure:
    """Every suite matching *sha* in the first SCAN_PAGES pages."""
    found: list[dict[str, Any]] = []
    for page in range(1, SCAN_PAGES + 1):
        batch = await _page(
            client,
            endpoint,
            {**params, "per_page": SCAN_PER_PAGE, "page": page},
            "list rule suites",
        )
        if isinstance(batch, ToolFailure):
            return batch
        if not isinstance(batch, list):
            return fail(f"❌ Unexpected response from {endpoint}: not a list")
        found += [
            s
            for s in batch
            if isinstance(s, dict)
            and str(s.get("after_sha", "")).lower().startswith(sha)
        ]
        if len(batch) < SCAN_PER_PAGE:
            break
    return found


@github_tool("listing rule suites")
async def github_list_rule_suites(
    repo_owner: str,
    repo_name: str,
    ref: str | None = None,
    time_period: str | None = None,
    actor_name: str | None = None,
    rule_suite_result: str | None = None,
    after_sha: str | None = None,
    head_sha: str | None = None,
    per_page: int = 30,
    page: int = 1,
) -> str:
    """Read-only: list rule suites, one compact line each (optionally by sha)."""
    sha = _wanted_sha(after_sha, head_sha)
    if isinstance(sha, ToolFailure):
        return sha
    endpoint = f"/repos/{repo_owner}/{repo_name}/rulesets/rule-suites"
    params = _params(
        ref=ref,
        time_period=time_period,
        actor_name=actor_name,
        rule_suite_result=rule_suite_result,
    )
    async with github_client_context() as client:
        if sha:
            suites = await _scan(client, endpoint, params, sha)
        else:
            params.update(per_page=per_page, page=page)
            suites = await _page(client, endpoint, params, "list rule suites")
    if isinstance(suites, ToolFailure):
        return suites
    if not isinstance(suites, list):
        return fail(f"❌ Unexpected response from {endpoint}: not a list")
    label = f"{repo_owner}/{repo_name}"
    if not suites:
        scope = f" matching sha {sha}" if sha else ""
        return f"0 rule suites{scope} for {label}"
    return "\n".join(
        [f"{len(suites)} rule suites for {label}", *map(_suite_line, suites)]
    )


@github_tool("getting rule suite")
async def github_get_rule_suite(
    repo_owner: str, repo_name: str, rule_suite_id: int
) -> str:
    """Read-only: one rule suite with every rule's source, enforcement, result."""
    endpoint = f"/repos/{repo_owner}/{repo_name}/rulesets/rule-suites/{rule_suite_id}"
    async with github_client_context() as client:
        data = await _page(client, endpoint, {}, f"get rule suite {rule_suite_id}")
    if isinstance(data, ToolFailure):
        return data
    if not isinstance(data, dict):
        return fail(f"❌ Unexpected response for rule suite {rule_suite_id}")
    rules = data.get("rule_evaluations") or []
    header = f"Rule suite {_suite_line(data)}\nrule_evaluations ({len(rules)}):"
    return "\n".join([header, *map(_rule_line, rules)])
