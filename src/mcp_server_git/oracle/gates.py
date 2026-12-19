"""Pure gate predicates for the oracle poster (#398).

Each returns a refusal reason, or None when the gate passes. No I/O.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from .github_api import OracleApiError

__all__ = [
    "ALLOWED_CHECKS",
    "guard_runs_for_pr",
    "name_allowed",
    "owner_approved",
    "rulesets_active",
    "select_guard_run",
]

ALLOWED_CHECKS = frozenset({"oracle-audit", "cross-model-review"})

Json = Mapping[str, Any]


def name_allowed(name: str) -> str | None:
    if name in ALLOWED_CHECKS:
        return None
    return f"check name {name!r} is not allowed"


def _login(review: Json) -> str:
    user = review.get("user")
    return str(user.get("login", "")) if isinstance(user, Mapping) else ""


def owner_approved(
    reviews: Sequence[Json], owner_login: str, head_sha: str
) -> str | None:
    """The owner's latest review must be APPROVED on exactly *head_sha*."""
    mine = [r for r in reviews if _login(r).lower() == owner_login.lower()]
    if not mine:
        return f"no review by owner {owner_login}"
    latest = max(
        mine, key=lambda r: (str(r.get("submitted_at") or ""), r.get("id") or 0)
    )
    if latest.get("state") != "APPROVED":
        return f"owner's latest review is {latest.get('state')}, not APPROVED"
    if latest.get("commit_id") != head_sha:
        return "owner's approval is not on the current head commit"
    return None


async def rulesets_active(
    rules: Sequence[Json], fetch_ruleset: Callable[[int], Awaitable[Json]]
) -> str | None:
    """Every ruleset behind the base branch's rules must exist and be active."""
    if not rules:
        return "no rules apply to the base branch"
    ids = {rule.get("ruleset_id") for rule in rules}
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        return "a branch rule has no ruleset id"
    for ruleset_id in sorted(i for i in ids if isinstance(i, int)):
        try:
            ruleset = await fetch_ruleset(ruleset_id)
        except OracleApiError as exc:  # fail closed: a failed lookup refuses
            return f"ruleset {ruleset_id} could not be fetched ({exc})"
        if ruleset.get("enforcement") != "active":
            return f"ruleset {ruleset_id} enforcement is {ruleset.get('enforcement')}"
    return None


def _on_pr(run: Json, event: str, head_sha: str, pr_number: int) -> bool:
    if run.get("event") != event or run.get("head_sha") != head_sha:
        return False
    linked = run.get("pull_requests") or []
    return not linked or any(p.get("number") == pr_number for p in linked)


def guard_runs_for_pr(
    runs: Sequence[Json], event: str, head_sha: str, pr_number: int
) -> list[Json]:
    """Runs of the configured event on this head, linked to this PR when linked."""
    return [r for r in runs if _on_pr(r, event, head_sha, pr_number)]


def select_guard_run(runs: Sequence[Json]) -> tuple[Json | None, str | None]:
    """The newest guard run and None, or None and the refusal reason."""
    if not runs:
        return None, "no guard run for head"
    newest = max(runs, key=lambda r: (str(r.get("created_at") or ""), r.get("id") or 0))
    if newest.get("status") != "completed":
        return None, "guard run still in progress"
    return newest, None
