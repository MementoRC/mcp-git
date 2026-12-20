"""Post for one PR after :func:`applicability.decide` (#398 phase 2).

A protected PR goes through the full gate (:func:`poster.post_oracle_checks`).
A PR with no protected path change gets both checks with conclusion success and
the fixed 'not applicable' summary, without the owner-approval gate. The
other guarantees stay: the two-name allow-list, the ruleset gate, the head
re-read immediately before the POSTs (a mismatch refuses), skipping checks
already passed, and the guard rerun afterwards.
"""

from .applicability import NOT_APPLICABLE_SUMMARY, Decision
from .config import OracleConfig
from .gates import rulesets_active
from .github_api import OracleApiError, PullRequest
from .port import OracleApiPort, PostResult
from .poster import post_oracle_checks
from .posting import (
    CHECKS,
    Target,
    already_done,
    post_all,
    pr_lock,
    refused,
    rerun_guard,
    target_mismatch,
)

__all__ = ["post_for_pr", "post_not_applicable"]


def _moved(first: PullRequest, now: PullRequest) -> str | None:
    if (now.head_sha, now.base_ref) != (first.head_sha, first.base_ref):
        return "head or base branch moved while the gates ran"
    if now.base_sha != first.base_sha:
        return "base commit moved while the gates ran"
    return None


async def _vet(
    api: OracleApiPort,
    config: OracleConfig,
    number: int,
    first: PullRequest,
    target: Target,
) -> tuple[list[str], tuple[str, ...]] | str:
    """The checks still to post and those already done, or the refusal reason."""
    if await api.get_owner_type() == "Organization":
        return "organization-owned repos are not supported in phase 1"
    reason = target_mismatch(first, target)
    if reason:
        return reason
    rules = await api.get_branch_rules(first.base_ref)
    reason = await rulesets_active(rules, api.get_ruleset)
    if reason:
        return reason
    existing = await api.list_check_runs(target.sha or first.head_sha)
    skipped = tuple(n for n in CHECKS if n in already_done(existing, config.app_id))
    reason = _moved(first, await api.get_pr(number))  # right before the POSTs
    return reason or ([n for n in CHECKS if n not in skipped], skipped)


async def post_not_applicable(
    slug: str,
    number: int,
    first: PullRequest,
    *,
    config: OracleConfig,
    api: OracleApiPort,
    target: Target | None = None,
) -> PostResult:
    """Post both checks as 'not applicable' for the PR as read in *first*."""
    target = target or Target()
    repo = config.repo(slug)
    if repo is None:
        return refused(f"{slug} is not configured for oracle checks")
    if api.slug.lower() != slug.lower():
        return refused(f"api is bound to {api.slug}, not {slug}")
    async with pr_lock(slug, number):
        try:
            vetted = await _vet(api, config, number, first, target)
        except OracleApiError as exc:
            return refused(f"GitHub lookup failed: {exc}", error=True)
        if isinstance(vetted, str):
            return refused(vetted)
        todo, skipped = vetted
        sha = target.sha or first.head_sha
        posted = await post_all(api, sha, todo, skipped, summary=NOT_APPLICABLE_SUMMARY)
        if posted.refusal:
            return posted
        return await rerun_guard(api, repo, number, posted, target)


async def post_for_pr(
    slug: str,
    number: int,
    pr: PullRequest,
    decision: Decision,
    *,
    config: OracleConfig,
    api: OracleApiPort,
    target: Target | None = None,
) -> PostResult:
    """The full gate for a protected PR, the not-applicable path otherwise."""
    if decision.not_applicable:
        return await post_not_applicable(
            slug, number, pr, config=config, api=api, target=target
        )
    return await post_oracle_checks(slug, number, config=config, api=api, target=target)
