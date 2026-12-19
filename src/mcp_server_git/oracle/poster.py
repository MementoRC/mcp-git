"""Post the oracle check runs on a PR head, only after every gate passes (#398).

Order: repo configured, api bound to that repo, personal repo, gates, list the
checks already posted, gates again (head and base must be unchanged), POST the
missing checks, rerun the guard run. A refusal before the POSTs posts nothing.

TODO(#398 phase 2): organization repos, the 'not applicable' path,
protected-path config and merge-queue re-posting.
"""

import asyncio
from dataclasses import replace
from typing import Any

from .config import OracleConfig, OracleRepo
from .gates import (
    ALLOWED_CHECKS,
    guard_runs_for_pr,
    owner_approved,
    rulesets_active,
    select_guard_run,
)
from .github_api import OracleApiError, PullRequest
from .port import OracleApiPort, PostResult

__all__ = ["OracleApiPort", "PostResult", "post_oracle_checks"]

_LOCKS: dict[tuple[str, int], asyncio.Lock] = {}
_CHECKS = tuple(sorted(ALLOWED_CHECKS))
_SUMMARY = (
    "Posted after the owner approved this exact commit and the rulesets were active."
)


def _refused(reason: str, head_sha: str | None = None) -> PostResult:
    return PostResult(head_sha=head_sha, refusal=reason)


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


def _already_done(runs: Any, app_id: int) -> set[str]:
    return {
        r.get("name")
        for r in runs
        if r.get("status") == "completed"
        and r.get("conclusion") == "success"
        and (r.get("app") or {}).get("id") == app_id
    } & set(_CHECKS)


async def _post_all(
    api: OracleApiPort, head_sha: str, names: list[str], skipped: tuple[str, ...]
) -> PostResult:
    posted: list[str] = []
    for name in names:
        try:
            await api.create_check_run(
                name, head_sha, title=name, summary=_SUMMARY, conclusion="success"
            )
        except OracleApiError as exc:
            return PostResult(
                head_sha=head_sha,
                posted=tuple(posted),
                skipped=skipped,
                refusal=f"posting {name} failed: {exc}",
            )
        posted.append(name)
    return PostResult(head_sha=head_sha, posted=tuple(posted), skipped=skipped)


async def _rerun_guard(
    api: OracleApiPort, repo: OracleRepo, number: int, done: PostResult
) -> PostResult:
    head = done.head_sha or ""
    try:
        runs = await api.list_workflow_runs(repo.guard_workflow, head)
        mine = guard_runs_for_pr(runs, repo.guard_event, head, number)
        run, reason = select_guard_run(mine)
        if run is None:
            return replace(done, rerun_error=reason)
        await api.rerun_workflow_run(run["id"])
    except OracleApiError as exc:
        return replace(done, rerun_error=f"guard rerun failed: {exc}")
    return replace(done, rerun_run_id=run["id"])


async def _checked(
    api: OracleApiPort, config: OracleConfig, owner: str, number: int
) -> tuple[PullRequest, list[str], tuple[str, ...]] | str:
    """The vetted PR and the checks still to post, or the refusal reason."""
    if await api.get_owner_type() == "Organization":
        return "organization-owned repos are not supported in phase 1"
    first, reason = await _gates_pass(api, number, owner, None)
    if reason:
        return reason
    existing = await api.list_check_runs(first.head_sha)
    skipped = tuple(n for n in _CHECKS if n in _already_done(existing, config.app_id))
    final, reason = await _gates_pass(api, number, owner, first)
    if reason:
        return reason
    return final, [n for n in _CHECKS if n not in skipped], skipped


async def post_oracle_checks(
    slug: str, pr_number: int, *, config: OracleConfig, api: OracleApiPort
) -> PostResult:
    """Run every gate for ``slug`` PR *pr_number*, then post and rerun the guard.

    Calls for the same PR are serialized so overlapping calls cannot both see
    the checks missing and post them twice.
    """
    lock = _LOCKS.setdefault((slug.lower(), pr_number), asyncio.Lock())
    async with lock:
        return await _post_locked(slug, pr_number, config, api)


async def _post_locked(
    slug: str, pr_number: int, config: OracleConfig, api: OracleApiPort
) -> PostResult:
    repo = config.repo(slug)
    if repo is None:
        return _refused(f"{slug} is not configured for oracle checks")
    if api.slug.lower() != slug.lower():
        return _refused(f"api is bound to {api.slug}, not {slug}")
    try:
        vetted = await _checked(api, config, slug.split("/")[0], pr_number)
    except OracleApiError as exc:
        return _refused(f"GitHub lookup failed: {exc}")
    if isinstance(vetted, str):
        return _refused(vetted)
    pr, todo, skipped = vetted
    posted = await _post_all(api, pr.head_sha, todo, skipped)
    if posted.refusal:
        return posted
    return await _rerun_guard(api, repo, pr_number, posted)
