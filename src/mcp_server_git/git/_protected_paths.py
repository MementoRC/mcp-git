"""Protected-path checks from the owner's ``policy.toml`` ``[[protected]]`` rules.

``mode = "deny"`` refuses with ``PROTECTED_PATH_REFUSED``; ``mode = "flag"``
allows the operation but appends a warning line to its result and logs at
WARNING. Everything fails closed: an unreadable ``policy.toml`` refuses, and so
does an unresolvable repo slug once any ``[[protected]]`` rule exists. With no
rules the check returns before it touches the repository.
"""

import functools
import logging
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from typing import Any

from ..identity.agent_gate import (
    AgentGatePolicyError,
    ProtectedRule,
    matches_any,
    normalize_repo_path,
    shared_policy,
)
from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure
from ._gate_lock import repo_gate_lock
from ._gate_slug import repo_slugs
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = [
    "check_paths",
    "check_pull",
    "current_branch_name",
    "deny_text",
    "gated_call",
    "path_rule_slugs",
    "protected_hits",
    "rule_slugs",
    "serialized",
    "staged_paths",
    "touches_protected",
]

_SHOWN = 10
_BREAK_GLASS = (
    "Break-glass is the owner's: edit agent-gate policy.toml by hand "
    "(board oracle-git-configuration). Agents cannot change it."
)


def _refusal(slug: str | None, hint: str) -> IdentityRefused:
    return IdentityRefused(PROTECTED_PATH_REFUSED, slug, None, hint)


def _rules_for(repo: Repo) -> tuple[str | None, list[ProtectedRule]]:
    try:
        protected = shared_policy().protected
    except AgentGatePolicyError as exc:
        raise _refusal(None, f"{exc}; path checks refuse until it is fixed") from exc
    if not protected:
        return None, []
    slugs = repo_slugs(repo)
    slug = slugs[0] if slugs else None
    if slug is None:
        raise _refusal(
            None,
            "agent-gate cannot resolve this repository's owner/repo from its "
            "remotes, so protected-path checks refuse (fail closed)",
        )
    lowered = {s.lower() for s in slugs}
    return slug, [r for r in protected if r.repo in lowered]


Reviewed = dict[str, frozenset[str]]


def _reviewed_map(raw: Iterable[str]) -> Reviewed:
    """``{normalized path: slugs it is reviewed through}`` from a path list.

    A path list may carry ``reviewed_by`` (``_rule_exemption.ReviewedPaths``);
    a plain list reviews nothing.
    """
    given = getattr(raw, "reviewed_by", {})
    return {n: s for p, s in given.items() if (n := normalize_repo_path(p))}


def _hits(
    rules: list[ProtectedRule], mode: str, paths: list[str], reviewed: Reviewed
) -> list[str]:
    """Paths a *mode* rule matches, each rule judged on its own.

    A rule does not hit a path reviewed through that rule's own slug.
    """
    selected = [r for r in rules if r.mode == mode]
    return [
        p
        for p in paths
        if any(
            r.repo not in reviewed.get(p, ()) and matches_any(r.patterns, p)
            for r in selected
        )
    ]


def deny_text(hits: list[str]) -> str:
    shown = ", ".join(hits[:_SHOWN])
    more = f" (and {len(hits) - _SHOWN} more)" if len(hits) > _SHOWN else ""
    return (
        f"{len(hits)} protected path(s) matched: {shown}{more}. "
        f"Agents may not change them. {_BREAK_GLASS}"
    )


def check_paths(repo: Repo, paths_fn: Callable[[], Iterable[str]]) -> list[str]:
    """Warning lines for ``flag`` matches; raises on a ``deny`` match.

    *paths_fn* runs only when a rule applies to this repository.

    Raises:
        IdentityRefused: ``PROTECTED_PATH_REFUSED``.
    """
    slug, rules = _rules_for(repo)
    if not rules:
        return []
    raw = paths_fn()
    paths = sorted({p for p in map(normalize_repo_path, raw) if p})
    reviewed = _reviewed_map(raw)
    if denied := _hits(rules, "deny", paths, reviewed):
        # A path list may carry a ``hint`` attribute (e.g. reviewed lookup failed).
        extra = getattr(raw, "hint", "")
        raise _refusal(slug, f"{deny_text(denied)} {extra}".strip())
    if flagged := _hits(rules, "flag", paths, reviewed):
        shown = ", ".join(flagged[:_SHOWN])
        logger.warning("Flagged protected path(s) in %s: %s", slug, shown)
        return [f"⚠️  Flagged: {len(flagged)} protected path(s) touched ({shown})"]
    return []


def protected_hits(
    repo: Repo, paths_fn: Callable[[], Iterable[str]]
) -> tuple[list[str], list[str]]:
    """``(deny-matched, flag-matched)`` paths of *paths_fn*; never raises on a match.

    *paths_fn* runs only when a rule applies to this repository. Its result's
    ``reviewed_by`` (if any) is honoured per rule, as in ``check_paths``.
    """
    rules = _rules_for(repo)[1]
    if not rules:
        return [], []
    raw = paths_fn()
    paths = sorted({p for p in map(normalize_repo_path, raw) if p})
    reviewed = _reviewed_map(raw)
    return _hits(rules, "deny", paths, reviewed), _hits(rules, "flag", paths, reviewed)


def rule_slugs(repo: Repo) -> list[str]:
    """Policy slugs of the ``[[protected]]`` rules that apply to *repo*."""
    return sorted({r.repo for r in _rules_for(repo)[1]})


def path_rule_slugs(repo: Repo, paths: Iterable[str]) -> dict[str, frozenset[str]]:
    """``{path: slugs of the rules matching it}`` for the protected ones of *paths*.

    Keys are the paths as given; a reviewed exemption is computed per rule, only
    through the reviewed tips of the slugs of the rules that protect a path.
    """
    rules = _rules_for(repo)[1]
    owners: dict[str, frozenset[str]] = {}
    for path in paths:
        norm = normalize_repo_path(path)
        slugs = frozenset(
            r.repo for r in rules if norm and matches_any(r.patterns, norm)
        )
        if slugs:
            owners[path] = slugs
    return owners


def touches_protected(repo: Repo, paths: Iterable[str]) -> bool:
    """Whether any of *paths* matches a rule (deny or flag) that applies to *repo*."""
    rules = _rules_for(repo)[1]
    normalized = (normalize_repo_path(p) for p in paths)
    return any(matches_any(rule.patterns, p) for p in normalized if p for rule in rules)


_PULL_UNCHECKED = "git_pull is not checked"


def check_pull(repo: Repo) -> list[str]:
    """Gate for ``git_pull``, which brings in paths that cannot be checked first.

    Raises:
        IdentityRefused: a ``deny`` rule applies to this repository.
    """
    slug, rules = _rules_for(repo)
    if any(r.mode == "deny" for r in rules):
        raise _refusal(
            slug, f"{_PULL_UNCHECKED}; use git_fetch then git_merge or git_rebase"
        )
    if rules:
        logger.warning("git_pull in %s: pulled paths were not checked", slug)
        return [f"⚠️  Flagged: {_PULL_UNCHECKED}; the pulled paths were not checked"]
    return []


def _checked_run(
    repo: Repo, paths_fn: Callable[[], Iterable[str]], run: Callable[[], str]
) -> str:
    try:
        warnings = check_paths(repo, paths_fn)
    except IdentityRefused as refusal:
        return refusal.as_failure()
    result = run()
    if warnings and not isinstance(result, ToolFailure):
        return "\n".join([result, *warnings])
    return result


def gated_call(
    repo: Repo, paths_fn: Callable[[], Iterable[str]], run: Callable[[], str]
) -> str:
    """Run *run* after the protected-path check; append any flag warnings.

    When rules apply to *repo*, check, *run* and any post-check inside it hold
    the repository gate lock (``repo_gate_lock``, reentrant), so another
    mcp-git call cannot move refs between the check and the act. A lock that
    cannot be taken in time refuses (``GATE_LOCK_TIMEOUT``).
    """
    try:
        rules = _rules_for(repo)[1]
    except IdentityRefused as refusal:
        return refusal.as_failure()
    if not rules:
        return _checked_run(repo, paths_fn, run)
    with ExitStack() as stack:
        try:
            stack.enter_context(repo_gate_lock(repo))
        except IdentityRefused as refusal:
            return refusal.as_failure()
        return _checked_run(repo, paths_fn, run)


def current_branch_name(repo: Repo) -> str | None:
    """Short name of the checked-out branch; ``None`` when HEAD is detached."""
    try:
        return repo.active_branch.name
    except TypeError:  # detached HEAD
        return None


def serialized(op: Callable[..., str]) -> Callable[..., str]:
    """*op* (``op(repo, **kwargs)``) run under the repository gate lock.

    For repository-mutating tools that are not gated themselves (checkout,
    index updates, abort, pull): they must not move HEAD, refs or the index
    in the middle of a gated check-then-act. The lock is taken when rules apply
    to the repository, or when that cannot be told (a policy or slug error:
    serialize rather than refuse a recovery tool). Without rules, *op* runs
    unlocked. A lock that cannot be taken refuses.
    """

    @functools.wraps(op)
    def locked(repo: Repo, **kwargs: Any) -> str:
        try:
            serialize = bool(_rules_for(repo)[1])
        except IdentityRefused:
            serialize = True
        if not serialize:
            return op(repo, **kwargs)
        try:
            with repo_gate_lock(repo):
                return op(repo, **kwargs)
        except IdentityRefused as refusal:
            return refusal.as_failure()

    return locked


def staged_paths(repo: Repo, amend: bool = False, strict: bool = False) -> list[str]:
    """Paths the next commit changes: renames count both sides, deletions too.

    With *amend* the diff is against ``HEAD^``. When no diff base exists (an
    unborn branch, a root commit) every staged path is returned. With *strict*
    a failed diff raises ``GitCommandError`` instead (the index listing cannot
    show a staged deletion).
    """
    args = ["--cached", "--no-renames", "--name-only", "-z"]
    if amend:
        args.append("HEAD^")
    try:
        out = repo.git.diff(*args, env=READ_ONLY_ENV)
    except GitCommandError as exc:  # no diff base: list the whole index instead
        if strict:
            raise
        logger.debug("staged diff: %s", clean_git_error_text(exc.stderr, "stderr"))
        out = repo.git.ls_files("--cached", "-z")
        out += "\0" + _head_tree_paths(repo, amend)
    return [p for p in str(out).split("\0") if p]


def _head_tree_paths(repo: Repo, amend: bool) -> str:
    """Paths in HEAD's tree (root amend: a staged deletion is absent from the index)."""
    if not amend:
        return ""
    try:
        return str(repo.git.ls_tree("-r", "--name-only", "-z", "HEAD"))
    except GitCommandError as exc:  # unborn branch: nothing in HEAD
        logger.debug("ls-tree HEAD: %s", clean_git_error_text(exc.stderr, "stderr"))
        return ""
