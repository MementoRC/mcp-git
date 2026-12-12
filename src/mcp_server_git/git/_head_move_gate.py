"""Protected-path check for tools that move HEAD or a branch onto other commits.

``git_reset <target>``, ``git_checkout``, ``git_create_branch`` (with checkout),
``git_branch_update`` and ``git_worktree_add`` can land unreviewed commits that
touch ``[[protected]]`` paths on a branch the agent then pushes. Each resolves
its target to a SHA once (``gated_head_move``); the same SHA feeds the check and
the operation, both inside ``gated_call``.

Incoming paths are those of ``rev-list <target> --not HEAD <reviewed tips>``
(``incoming_commit_paths``). A protected path is exempt only when its entry in
the target equals the entry in a reviewed tip (content, not name). An
incomplete reviewed-tip lookup exempts nothing.
"""

from collections.abc import Callable

from ..identity.agent_gate import normalize_repo_path
from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import Repo
from ..utils.tool_failure import fail
from ._incoming_paths import IncomingPaths, incoming_commit_paths, resolve_commit
from ._merge_result_paths import changed_paths
from ._protected_paths import gated_call, protected_hits, rule_slugs, touches_protected
from ._reviewed_content import unreviewed_content_paths
from ._reviewed_refs import LOOKUP_FAILED_HINT, reviewed_lookup

__all__ = ["gated_head_move", "head_move_paths"]


def _head_sha(repo: Repo) -> str:
    try:
        return resolve_commit(repo, "HEAD")
    except ValueError as exc:
        raise IdentityRefused(
            PROTECTED_PATH_REFUSED,
            None,
            None,
            f"HEAD cannot be resolved ({exc}); refusing (fail closed)",
        ) from exc


def _tips_for(
    repo: Repo, incoming: IncomingPaths, derived: list[str]
) -> tuple[list[str], str]:
    """``(reviewed tips, hint)``; the tips are empty whenever the lookup is incomplete."""
    if incoming.hint:
        return [], incoming.hint
    if incoming.tips or not derived or not touches_protected(repo, derived):
        return list(incoming.tips), ""
    tips, complete = reviewed_lookup(repo, rule_slugs(repo))
    return (tips, "") if complete else ([], LOOKUP_FAILED_HINT)


def head_move_paths(
    repo: Repo, target: str, with_tree: bool = False, head: str | None = None
) -> list[str]:
    """Protected-path candidates of moving HEAD (or a branch) onto *target*.

    *target* is a resolved SHA. With *with_tree* the paths differing between
    HEAD and the target tree count too (a new worktree starts at the target).
    Only paths matching a protected rule and not equal to a reviewed tip's
    entry are returned; a ``hint`` attribute carries the lookup-failed text.

    Raises:
        IdentityRefused: ``PROTECTED_PATH_REFUSED`` when HEAD or git fail.
    """
    head = head or _head_sha(repo)
    found = incoming_commit_paths(repo, target, head)
    incoming = found if isinstance(found, IncomingPaths) else IncomingPaths(found)
    derived = changed_paths(repo, head, target) if with_tree else []
    paths = sorted({*incoming, *derived})
    tips, hint = _tips_for(repo, incoming, derived)
    deny, flag = protected_hits(repo, lambda: paths)
    hits = {*deny, *flag}
    relevant = [p for p in paths if normalize_repo_path(p) in hits]
    result = IncomingPaths(
        sorted(unreviewed_content_paths(repo, target, tips, relevant))
    )
    result.hint = hint
    return result


def _head_moved_failure(checked: str, now: str) -> str:
    hint = (
        f"HEAD moved from {checked[:12]} to {now[:12]} after the protected-path "
        "check; refusing (fail closed). Retry the operation."
    )
    return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, hint).as_failure()


def gated_head_move(
    repo: Repo, ref: str, run: Callable[[str], str], with_tree: bool = False
) -> str:
    """Resolve *ref* once, check what moving onto it brings in, then ``run(sha)``.

    The HEAD the check compared against is read again right before ``run``; a
    HEAD that moved in between refuses instead of running unchecked.
    """
    try:
        sha = resolve_commit(repo, ref)
    except ValueError as exc:
        return fail(f"❌ {exc}")
    checked: list[str] = []

    def paths() -> list[str]:
        checked.append(_head_sha(repo))
        return head_move_paths(repo, sha, with_tree, head=checked[0])

    def guarded() -> str:
        if checked:  # no check ran when no protected rule applies
            try:
                now = _head_sha(repo)
            except IdentityRefused as refusal:
                return refusal.as_failure()
            if now != checked[0]:
                return _head_moved_failure(checked[0], now)
        return run(sha)

    return gated_call(repo, paths, guarded)
