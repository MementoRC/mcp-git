"""Agents never merge on oracle-gated repos (board oracle-git-configuration seq 68).

A repo is *gated* when it is listed in ``[policy] gated_repos`` or has an
ACTIVE ruleset whose name is in ``[policy] gated_ruleset_names`` (default
``oracle-ruleset``). On a gated repo every merge route is refused, whatever
the identity and whatever ``strict`` says; the owner merges by hand.

Enforced at two layers, like :mod:`owner_ops`:

* **Primary:** the ``merges_pr`` registry tag, checked by the lean dispatch
  (:func:`refuse_if_gated_merge_tool`).
* **Backstop:** the GitHub client (:func:`refuse_rest_merge`,
  :func:`refuse_graphql_merge`) and the ``gh`` runner (:func:`refuse_gh_merge`).

The ruleset lookup is cached per repo for :data:`CACHE_TTL_S`. If it fails the
merge is refused (fail closed); a failed lookup is never cached.
"""

import logging
import time
from collections.abc import Sequence
from typing import Any

import aiohttp

from .app_api import api_base_url
from .broker import resolve
from .context import current_target
from .merge_routes import gh_merge_route, graphql_merge_field, rest_merge_slug
from .policy import current_policy
from .refusal import GATED_REPO_MERGE_REFUSED, IdentityRefused

logger = logging.getLogger(__name__)

__all__ = [
    "CACHE_TTL_S",
    "GATED_MERGE_HINT",
    "refuse_gh_merge",
    "refuse_graphql_merge",
    "refuse_if_gated",
    "refuse_if_gated_merge_tool",
    "refuse_rest_merge",
    "reset_gate_cache",
]

CACHE_TTL_S = 300.0
_TIMEOUT = aiohttp.ClientTimeout(total=15)
_PER_PAGE = 100
_MAX_PAGES = 5

GATED_MERGE_HINT = (
    "Agents never merge on oracle-gated repos (board oracle-git-configuration "
    "seq 68). Open/settle the PR as the repo's bot identity (CIFrameworkBot via "
    "the pilot clone and its git MCP); the owner approves as code owner and "
    "merges by hand in the GitHub UI."
)

_cache: dict[str, tuple[float, bool]] = {}


def reset_gate_cache() -> None:
    """Forget cached ruleset lookups (tests only)."""
    _cache.clear()


def _refusal(slug: str | None, hint: str) -> IdentityRefused:
    return IdentityRefused(
        GATED_REPO_MERGE_REFUSED, slug or current_target.get(), None, hint
    )


class _LookupError(Exception):
    """The ruleset listing could not be read."""


async def _fetch_page(
    session: aiohttp.ClientSession, slug: str, page: int, token: str | None
) -> list[Any]:
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "MCP-Git-Server/1.1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"{api_base_url()}/repos/{slug}/rulesets"
    params = {"per_page": str(_PER_PAGE), "page": str(page)}
    async with session.get(url, headers=headers, params=params) as response:
        if response.status != 200:
            raise _LookupError(f"HTTP {response.status}")
        data = await response.json()
    if not isinstance(data, list):
        raise _LookupError("unexpected response shape")
    return data


async def _rulesets(slug: str, token: str | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        for page in range(1, _MAX_PAGES + 1):
            batch = await _fetch_page(session, slug, page, token)
            items.extend(x for x in batch if isinstance(x, dict))
            if len(batch) < _PER_PAGE:
                return items
    raise _LookupError(f"more than {_MAX_PAGES * _PER_PAGE} rulesets")


def _has_gate_ruleset(rulesets: list[dict[str, Any]], names: frozenset[str]) -> bool:
    return any(
        r.get("enforcement") == "active" and str(r.get("name", "")).lower() in names
        for r in rulesets
    )


async def _auto_detected(slug: str, token: str | None) -> bool:
    key = slug.lower()
    hit = _cache.get(key)
    if hit and time.monotonic() < hit[0]:
        return hit[1]
    try:
        rulesets = await _rulesets(slug, token)
    except (_LookupError, aiohttp.ClientError, TimeoutError, ValueError) as exc:
        logger.warning("Ruleset lookup for %s failed (%s); refusing merge", slug, exc)
        raise _refusal(
            slug,
            f"Could not verify whether {slug} is oracle-gated ({exc}); merges are "
            f"refused until the ruleset lookup succeeds. {GATED_MERGE_HINT}",
        ) from exc
    gated = _has_gate_ruleset(rulesets, current_policy().gated_ruleset_names)
    _cache[key] = (time.monotonic() + CACHE_TTL_S, gated)
    return gated


def _configured(slug: str) -> bool:
    return slug.lower() in current_policy().gated_repos


async def refuse_if_gated(slug: str | None, token: str | None) -> None:
    """Refuse a merge on *slug* when it is gated (or cannot be judged).

    Raises:
        IdentityRefused: ``GATED_REPO_MERGE_REFUSED``.
    """
    if not slug or "/" not in slug:
        raise _refusal(
            None,
            "Cannot tell which repository this merge targets, so it is refused. "
            + GATED_MERGE_HINT,
        )
    if _configured(slug) or await _auto_detected(slug, token):
        raise _refusal(slug, GATED_MERGE_HINT)


async def refuse_rest_merge(method: str, endpoint: str, token: str | None) -> None:
    """Backstop for a REST merge route (client layer)."""
    slug = rest_merge_slug(method, endpoint)
    if slug:
        await refuse_if_gated(slug, token)


async def refuse_graphql_merge(query: str, token: str | None) -> None:
    """Backstop for a GraphQL merge mutation; the repo is the call's target."""
    if graphql_merge_field(query):
        await refuse_if_gated(current_target.get(), token)


async def refuse_gh_merge(
    args: Sequence[str], repo_slug: str | None, token: str | None
) -> None:
    """Backstop for ``gh pr merge`` / ``gh api`` merge routes (``gh`` runner)."""
    is_merge, route_slug = gh_merge_route(args)
    if is_merge:
        await refuse_if_gated(route_slug or repo_slug, token)


async def refuse_if_gated_merge_tool(merges_pr: bool) -> None:
    """Dispatch-time check for a ``merges_pr``-tagged tool, before any request.

    With no repo target the client backstop judges the actual route instead.
    """
    target = current_target.get()
    if not merges_pr or not target or "/" not in target:
        return
    if _configured(target):
        raise _refusal(target, GATED_MERGE_HINT)
    await refuse_if_gated(target, (await resolve(target)).token)
