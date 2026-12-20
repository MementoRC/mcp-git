"""Post the oracle check runs on a PR head, only after every gate passes (#398).

Order: repo configured, api bound to that repo, personal repo, gates, list the
checks already posted, gates again (head and base must be unchanged), POST the
missing checks, rerun the guard run. A refusal before the POSTs posts nothing.

This is the full gate (owner approval at the head). The 'not applicable' path
and the choice between the two live in :mod:`dispatch`; a :class:`Target`
moves the POST to a merge-group commit. Organization repos stay refused.
"""

from .applicability import NOT_APPLICABLE_SUMMARY
from .config import OracleConfig
from .gates import owner_approved, rulesets_active
from .github_api import OracleApiError, PullRequest
from .port import OracleApiPort, PostResult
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

__all__ = ["OracleApiPort", "PostResult", "post_oracle_checks"]

_SUMMARY = (
    "Posted after the owner approved this exact commit and the rulesets were active."
)


def _moved(first: PullRequest, now: PullRequest) -> str | None:
    if now.head_sha != first.head_sha:
        return "head moved while the gates ran"
    if now.base_ref != first.base_ref:
        return "base branch changed while the gates ran"
    return None


async def _gates_pass(
    api: OracleApiPort, number: int, owner: str, first: PullRequest | None
) -> tuple[PullRequest, str | None]:
    """Read the PR and run every gate on it; *first* is the earlier read to match."""
    pr = await api.get_pr(number)
    reason = _moved(first, pr) if first else None
    reason = reason or owner_approved(
        await api.list_reviews(number), owner, pr.head_sha
    )
    if reason is None:
        rules = await api.get_branch_rules(pr.base_ref)
        reason = await rulesets_active(rules, api.get_ruleset)
    return pr, reason


async def _checked(
    api: OracleApiPort, config: OracleConfig, owner: str, number: int, target: Target
) -> tuple[PullRequest, list[str], tuple[str, ...]] | str:
    """The vetted PR and the checks still to post, or the refusal reason."""
    if await api.get_owner_type() == "Organization":
        return "organization-owned repos are not supported in phase 1"
    first, reason = await _gates_pass(api, number, owner, None)
    reason = reason or target_mismatch(first, target)
    if reason:
        return reason
    existing = await api.list_check_runs(target.sha or first.head_sha)
    done = already_done(existing, config.app_id, not_summary=NOT_APPLICABLE_SUMMARY)
    skipped = tuple(n for n in CHECKS if n in done)
    final, reason = await _gates_pass(api, number, owner, first)
    if reason:
        return reason
    return final, [n for n in CHECKS if n not in skipped], skipped


async def post_oracle_checks(
    slug: str,
    pr_number: int,
    *,
    config: OracleConfig,
    api: OracleApiPort,
    target: Target | None = None,
) -> PostResult:
    """Run every gate for ``slug`` PR *pr_number*, then post and rerun the guard.

    Calls for the same PR are serialized so overlapping calls cannot both see
    the checks missing and post them twice.
    """
    async with pr_lock(slug, pr_number):
        return await _post_locked(slug, pr_number, config, api, target or Target())


async def _post_locked(
    slug: str, pr_number: int, config: OracleConfig, api: OracleApiPort, target: Target
) -> PostResult:
    repo = config.repo(slug)
    if repo is None:
        return refused(f"{slug} is not configured for oracle checks")
    if api.slug.lower() != slug.lower():
        return refused(f"api is bound to {api.slug}, not {slug}")
    try:
        vetted = await _checked(api, config, slug.split("/")[0], pr_number, target)
    except OracleApiError as exc:
        return refused(f"GitHub lookup failed: {exc}", error=True)
    if isinstance(vetted, str):
        return refused(vetted)
    pr, todo, skipped = vetted
    sha = target.sha or pr.head_sha
    posted = await post_all(api, sha, todo, skipped, summary=_SUMMARY)
    if posted.refusal:
        return posted
    return await rerun_guard(api, repo, pr_number, posted, target)
