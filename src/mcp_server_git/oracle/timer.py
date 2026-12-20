"""One pass of the oracle timer over every open PR and merge-queue entry (#398).

For each configured repo: decide per open PR (not applicable or protected),
post accordingly, then re-post at the merge-group commit of each queue entry.
A failing repo or PR becomes an ``error`` line; the rest still run.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace

from ..identity.refusal import IdentityRefused
from .applicability import decide
from .config import OracleConfig, OracleConfigError, OracleRepo
from .dispatch import post_for_pr
from .github_api import OracleApiError, open_api
from .merge_queue import parse_queue_refs, queue_target
from .port import OracleApiPort, PostResult
from .posting import Target, target_mismatch
from .token import mint_oracle_token

__all__ = ["Line", "run_once"]

Mint = Callable[[OracleConfig, str, str], Awaitable[str]]
_PR_TARGET = Target(rerun_idle=False, rerun_required=False)


@dataclass(frozen=True)
class Line:
    """One outcome. ``result``: posted, unchanged, not_ready, dry_run, error."""

    repo: str
    pr: int | None
    kind: str
    result: str
    decision: str = "-"
    sha: str = "-"
    detail: str = ""

    @property
    def is_error(self) -> bool:
        return self.result == "error"

    def render(self) -> str:
        pr = "-" if self.pr is None else str(self.pr)
        text = (
            f"repo={self.repo} pr={pr} kind={self.kind} sha={self.sha[:7]} "
            f"decision={self.decision} result={self.result}"
        )
        detail = " ".join(self.detail.split())
        return f"{text} detail={detail}" if detail else text


def _from_result(base: Line, result: PostResult) -> Line:
    base = replace(base, sha=result.head_sha or base.sha)
    if result.refusal:
        outcome = "error" if result.error else "not_ready"
        return replace(base, result=outcome, detail=result.refusal)
    if result.rerun_error:
        return replace(base, result="error", detail=result.rerun_error)
    note = result.rerun_note or ""
    if result.posted:
        detail = f"posted={','.join(result.posted)} rerun={result.rerun_run_id} {note}"
        return replace(base, result="posted", detail=detail)
    return replace(base, result="unchanged", detail=note)


async def _process(
    config: OracleConfig,
    repo: OracleRepo,
    api: OracleApiPort,
    number: int,
    kind: str,
    target: Target,
    dry_run: bool,
) -> Line:
    pr = await api.get_pr(number)
    base = Line(repo.slug, number, kind, "not_ready", sha=target.sha or pr.head_sha)
    mismatch = target_mismatch(pr, target)
    if mismatch:
        return replace(base, detail=mismatch)
    decision = await decide(api, repo, number, pr, group_sha=target.sha)
    label = "not_applicable" if decision.not_applicable else "protected"
    base = replace(base, decision=label)
    if dry_run:
        return replace(base, result="dry_run", detail=decision.reason)
    result = await post_for_pr(
        repo.slug, number, pr, decision, config=config, api=api, target=target
    )
    return _from_result(base, result)


async def _attempt(
    config: OracleConfig,
    repo: OracleRepo,
    api: OracleApiPort,
    number: int,
    kind: str,
    target: Target,
    dry_run: bool,
) -> Line:
    try:
        return await _process(config, repo, api, number, kind, target, dry_run)
    except OracleApiError as exc:
        return Line(repo.slug, number, kind, "error", detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - one PR must not stop the sweep
        # Exception, not BaseException: cancellation still propagates.
        return Line(repo.slug, number, kind, "error", detail=type(exc).__name__)


async def _sweep(
    config: OracleConfig,
    repo: OracleRepo,
    api: OracleApiPort,
    dry_run: bool,
    lines: list[Line],
) -> None:
    open_prs = set(await api.list_open_prs())
    for number in sorted(open_prs):
        lines.append(
            await _attempt(config, repo, api, number, "pr", _PR_TARGET, dry_run)
        )
    # One merge group may batch several PRs; decide() blocks a group whose
    # protected paths are not all this PR's own (see applicability._group_reason).
    for entry in parse_queue_refs(await api.list_queue_refs()):
        if entry.number in open_prs:
            target = queue_target(entry)
            lines.append(
                await _attempt(
                    config, repo, api, entry.number, "queue", target, dry_run
                )
            )


async def _run_repo(
    config: OracleConfig, repo: OracleRepo, dry_run: bool, mint: Mint
) -> list[Line]:
    lines: list[Line] = []
    owner, _, name = repo.slug.partition("/")
    try:
        token = await mint(config, owner, name)
        async with open_api(token, owner, name) as api:
            await _sweep(config, repo, api, dry_run, lines)
    except (OracleApiError, IdentityRefused, OracleConfigError) as exc:
        lines.append(Line(repo.slug, None, "repo", "error", detail=str(exc)))
    except Exception as exc:  # noqa: BLE001 - one repo must not stop the others
        lines.append(Line(repo.slug, None, "repo", "error", detail=type(exc).__name__))
    return lines


async def run_once(
    config: OracleConfig,
    *,
    only: Sequence[str] = (),
    dry_run: bool = False,
    mint: Mint = mint_oracle_token,
) -> list[Line]:
    """Sweep the configured repos (or just those in *only*); never raises."""
    lines: list[Line] = []
    wanted = [slug.lower() for slug in only]
    for slug in only:
        if config.repo(slug) is None:
            lines.append(Line(slug, None, "repo", "error", detail="not configured"))
    for repo in config.repos:
        if not wanted or repo.slug.lower() in wanted:
            lines.extend(await _run_repo(config, repo, dry_run, mint))
    return lines
