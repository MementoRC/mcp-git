"""Agents never merge on oracle-gated repos (board oracle-git-configuration seq 68).

A repo is *gated* when it is in the effective gated set (identities.toml
``[policy] gated_repos`` ∪ policy.toml ``[gated] repos`` ∪ detected.toml) or has
an ACTIVE ruleset named in either config's ruleset names (default
``oracle-ruleset``); auto-detected repos are recorded in detected.toml. On a gated repo every merge route is refused, whatever
the identity and whatever ``strict`` says; the owner merges by hand.

Enforced at two layers, like :mod:`owner_ops`:

* **Primary:** the ``merges_pr`` registry tag, checked by the lean dispatch
  (:func:`refuse_if_gated_merge_tool`).
* **Backstop:** the GitHub client (:func:`refuse_rest_merge`,
  :func:`refuse_graphql_merge`) and the ``gh`` runner (:func:`refuse_gh_merge`).

The ruleset lookup is cached per repo for :data:`CACHE_TTL_S`. If it fails the
merge is refused (fail closed); a failed lookup is never cached.
"""

import itertools
import logging
import time
from collections.abc import Sequence
from typing import Any

import aiohttp

from .agent_gate import (
    DetectedGateError,
    EffectiveGate,
    effective_gate,
    record_detected,
)
from .app_api import api_base_url
from .broker import resolve
from .config import IdentityError
from .context import current_target
from .merge_routes import gh_merge_route, graphql_merge_field, rest_merge_slug
from .refusal import (
    DETECTED_GATE_UNREADABLE,
    GATED_REPO_MERGE_REFUSED,
    IdentityRefused,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CACHE_TTL_S",
    "GATED_MERGE_HINT",
    "refuse_gh_merge",
    "refuse_gh_merge_configured",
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

_cache: dict[str, tuple[float, frozenset[str], int]] = {}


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
    params = {
        "per_page": str(_PER_PAGE),
        "page": str(page),
        "includes_parents": "true",
    }
    async with session.get(url, headers=headers, params=params) as response:
        if response.status != 200:
            raise _LookupError(f"HTTP {response.status}")
        data = await response.json()
    if not isinstance(data, list):
        raise _LookupError("unexpected response shape")
    return data


def _active_name(entry: Any) -> str | None:
    """Lower-cased name of an ACTIVE ruleset, None when it is not active.

    Raises:
        _LookupError: the entry cannot be judged (not an object, or name or
            enforcement missing or not a string) -- fail closed.
    """
    if not isinstance(entry, dict):
        raise _LookupError("malformed ruleset entry")
    name, enforcement = entry.get("name"), entry.get("enforcement")
    if not isinstance(name, str) or not isinstance(enforcement, str):
        raise _LookupError("ruleset entry lacks name or enforcement")
    return name.strip().lower() if enforcement == "active" else None


async def _active_ruleset_names(slug: str, token: str | None) -> frozenset[str]:
    names: set[str] = set()
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        for page in range(1, _MAX_PAGES + 1):
            batch = await _fetch_page(session, slug, page, token)
            names.update(n for n in map(_active_name, batch) if n is not None)
            if len(batch) < _PER_PAGE:
                return frozenset(names)
    raise _LookupError(f"more than {_MAX_PAGES * _PER_PAGE} rulesets")


_started = itertools.count()


async def _auto_detected(slug: str, token: str | None) -> bool:
    """Whether an active ruleset named in the CURRENT policy gates *slug*.

    The cache holds the repo's active ruleset names, not a verdict, so a policy
    edit applies at once. Writes are fenced by lookup start order: an older
    lookup finishing last never replaces (and is merged with) a newer one.
    """
    key = slug.lower()
    hit = _cache.get(key)
    if hit and time.monotonic() < hit[0]:
        active = hit[1]
    else:
        started = next(_started)
        try:
            active = await _active_ruleset_names(slug, token)
        except (_LookupError, aiohttp.ClientError, TimeoutError, ValueError) as exc:
            logger.warning(
                "Ruleset lookup for %s failed (%s); refusing merge", slug, exc
            )
            raise _refusal(
                slug,
                f"Could not verify whether {slug} is oracle-gated ({exc}); merges "
                f"are refused until the ruleset lookup succeeds. {GATED_MERGE_HINT}",
            ) from exc
        newer = _cache.get(key)
        if newer and newer[2] > started:
            active = active | newer[1]
        else:
            _cache[key] = (time.monotonic() + CACHE_TTL_S, active, started)
    gated = bool(active & _gate_policy(slug).gated_ruleset_names)
    if gated:
        record_detected(slug)
    return gated


def _gate_policy(slug: str | None) -> EffectiveGate:
    """The live effective gate set; an unreadable policy refuses (fail closed)."""
    try:
        return effective_gate()
    except DetectedGateError as exc:
        raise IdentityRefused(
            DETECTED_GATE_UNREADABLE,
            slug or current_target.get(),
            None,
            f"{exc}; merges are refused until it is fixed. {GATED_MERGE_HINT}",
        ) from exc
    except IdentityError as exc:  # includes AgentGatePolicyError
        raise _refusal(
            slug,
            f"A gate policy is unreadable ({exc}); merges are refused until "
            f"it is fixed. {GATED_MERGE_HINT}",
        ) from exc


def _configured(slug: str) -> bool:
    return slug.lower() in _gate_policy(slug).gated_repos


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


def refuse_gh_merge_configured(args: Sequence[str], repo_slug: str | None) -> None:
    """Pre-identity check: refuse a ``gh`` merge on an explicitly gated repo.

    Needs no token, so a strict-mode identity failure cannot mask the gated
    refusal. Auto-detection still runs in :func:`refuse_gh_merge`.
    """
    is_merge, route_slug = gh_merge_route(args)
    slug = route_slug or repo_slug
    if is_merge and slug and "/" in slug and _configured(slug):
        raise _refusal(slug, GATED_MERGE_HINT)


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
