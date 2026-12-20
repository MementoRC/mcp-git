"""Decide whether a PR touches any protected path (#398 phase 2).

The protected list comes from the repo's trusted config read at the PR's BASE
commit (never the head, so a PR cannot edit the list that judges it). The
changed files come from ``pulls/N/files`` (merge base to head). The decision
fails closed: no ``protected_source``, a missing or unparseable source file, an
empty list, or an ``.acceptance.yml`` whose integration branch is not the PR's
base all mean "protected", i.e. the full gate.

For a merge-queue entry the guard also diffs the group against its first
parent, so a not-applicable answer needs that diff to be clean too.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .config import ACCEPTANCE_YML, OracleRepo, ProtectedSource
from .github_api import OracleListTooLong, PullRequest
from .path_match import compile_patterns, first_protected, foreign_protected
from .port import OracleApiPort
from .protected import (
    ProtectedSourceError,
    parse_acceptance_yml,
    parse_guard_inputs,
)

__all__ = ["NOT_APPLICABLE_SUMMARY", "Decision", "decide"]

NOT_APPLICABLE_SUMMARY = "not applicable: no protected paths changed"
_COMPARE_FILE_CAP = 300  # compare lists at most this many files


@dataclass(frozen=True)
class Decision:
    """``not_applicable`` True means no protected path changed in the PR.

    ``blocked`` means even the full gate must not post: the merge group holds
    something this PR's own gate cannot vouch for.
    """

    not_applicable: bool
    reason: str
    blocked: bool = False


async def _read_patterns(
    api: OracleApiPort, source: ProtectedSource, pr: PullRequest
) -> tuple[str, ...]:
    text = await api.get_file(source.path, pr.base_sha)
    if text is None:
        raise ProtectedSourceError(f"{source.path} is missing at the base commit")
    if source.kind != ACCEPTANCE_YML:
        return parse_guard_inputs(text, source.inputs)
    config = parse_acceptance_yml(text)
    if config.integration_branch != pr.base_ref:
        raise ProtectedSourceError(
            f"PR base {pr.base_ref!r} is not the integration branch "
            f"{config.integration_branch!r}"
        )
    return config.patterns


async def _group_reason(
    api: OracleApiPort,
    group_sha: str,
    patterns: tuple[re.Pattern[str], ...],
    own_files: Sequence[str],
) -> str | None:
    """Why the merge group cannot be vouched for from this PR alone, or None.

    GitHub may batch several PRs into one group commit but names the ref after
    one of them. A protected path in the group diff that this PR does not change
    belongs to a sibling whose approval is not checked here, so it blocks.
    """
    parent = await api.get_first_parent(group_sha)
    status, paths = await api.compare(parent, group_sha)
    if status != "ahead":
        return f"queue compare status is {status!r}, not 'ahead'"
    if len(paths) >= _COMPARE_FILE_CAP:
        return "queue compare may be truncated"
    hit = foreign_protected(paths, own_files, patterns)
    return None if hit is None else f"queue group changes protected path: {hit}"


async def decide(
    api: OracleApiPort,
    repo: OracleRepo,
    number: int,
    pr: PullRequest,
    *,
    group_sha: str | None = None,
) -> Decision:
    """Protected (full gate) or not applicable for PR *number* as read in *pr*.

    With *group_sha* (a merge-queue entry) the group's own diff must be clean too.
    """
    if repo.protected_source is None:
        return Decision(False, "no protected_source configured")
    try:
        patterns = compile_patterns(
            await _read_patterns(api, repo.protected_source, pr)
        )
    except ProtectedSourceError as exc:
        return Decision(False, f"fail closed: {exc}")
    try:
        files = await api.list_pr_files(number)
    except OracleListTooLong as exc:
        return Decision(False, f"too many changed files to list: {exc}")
    if group_sha is not None:
        reason = await _group_reason(api, group_sha, patterns, files)
        if reason:
            return Decision(False, reason, blocked=True)
    hit = first_protected(files, patterns)
    if hit is not None:
        return Decision(False, f"protected path changed: {hit}")
    return Decision(True, "no protected paths changed")
