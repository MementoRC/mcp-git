"""Steps shared by the full-gate poster and the 'not applicable' poster (#398)."""

import asyncio
from dataclasses import dataclass, replace
from typing import Any

from .config import OracleRepo
from .gates import ALLOWED_CHECKS, guard_runs_for_pr, select_guard_run
from .github_api import OracleApiError, PullRequest
from .port import OracleApiPort, PostResult

__all__ = [
    "CHECKS",
    "Target",
    "already_done",
    "pr_lock",
    "post_all",
    "refused",
    "rerun_guard",
    "target_mismatch",
]

CHECKS = tuple(sorted(ALLOWED_CHECKS))
_LOCKS: dict[tuple[str, int], asyncio.Lock] = {}


@dataclass(frozen=True)
class Target:
    """Where to post. The default is the PR head with the repo's guard event.

    ``sha`` overrides the commit (a merge-group commit); ``expect_head`` and
    ``expect_base`` must equal the PR's current head and base branch;
    ``event`` overrides the guard event used to find the run to rerun.
    ``rerun_idle`` False skips the rerun when nothing new was posted;
    ``rerun_required`` False reports a missing or running guard run as a note.
    """

    sha: str | None = None
    expect_head: str | None = None
    expect_base: str | None = None
    event: str | None = None
    rerun_idle: bool = True
    rerun_required: bool = True


def refused(
    reason: str, head_sha: str | None = None, *, error: bool = False
) -> PostResult:
    return PostResult(head_sha=head_sha, refusal=reason, error=error)


def pr_lock(slug: str, number: int) -> asyncio.Lock:
    return _LOCKS.setdefault((slug.lower(), number), asyncio.Lock())


def target_mismatch(pr: PullRequest, target: Target) -> str | None:
    if target.expect_head and pr.head_sha != target.expect_head:
        return "PR head is not the commit this queue entry was made from"
    if target.expect_base and pr.base_ref != target.expect_base:
        return "PR base branch is not the queue's target branch"
    return None


def already_done(runs: Any, app_id: int) -> set[str]:
    return {
        r.get("name")
        for r in runs
        if r.get("status") == "completed"
        and r.get("conclusion") == "success"
        and (r.get("app") or {}).get("id") == app_id
    } & set(CHECKS)


async def post_all(
    api: OracleApiPort,
    sha: str,
    names: list[str],
    skipped: tuple[str, ...],
    *,
    summary: str,
    conclusion: str = "success",
) -> PostResult:
    posted: list[str] = []
    for name in names:
        try:
            await api.create_check_run(
                name, sha, title=name, summary=summary, conclusion=conclusion
            )
        except OracleApiError as exc:
            return PostResult(
                head_sha=sha,
                posted=tuple(posted),
                skipped=skipped,
                refusal=f"posting {name} failed: {exc}",
                error=True,
            )
        posted.append(name)
    return PostResult(head_sha=sha, posted=tuple(posted), skipped=skipped)


async def rerun_guard(
    api: OracleApiPort,
    repo: OracleRepo,
    number: int,
    done: PostResult,
    target: Target,
) -> PostResult:
    """Rerun the newest guard run on the posted commit (see :class:`Target`)."""
    if not done.posted and not target.rerun_idle:
        return done
    sha = done.head_sha or ""
    event = target.event or repo.guard_event
    try:
        runs = await api.list_workflow_runs(repo.guard_workflow, sha)
        run, reason = select_guard_run(guard_runs_for_pr(runs, event, sha, number))
        if run is None and target.rerun_required:
            return replace(done, rerun_error=reason)
        if run is None:
            return replace(done, rerun_note=reason)
        await api.rerun_workflow_run(run["id"])
    except OracleApiError as exc:
        return replace(done, rerun_error=f"guard rerun failed: {exc}")
    return replace(done, rerun_run_id=run["id"])
