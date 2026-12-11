"""Post-condition check, with rollback, for rebase and cherry-pick.

What a replay produces cannot be predicted from the commits it replays: a
reviewed upstream rename can carry a replayed edit into a protected path, and
``--onto`` an older base can drop a protected file from the branch. So after the
operation succeeds, the paths that differ between the old tip and the new HEAD
are checked against the protected rules (a path stays exempt only when its entry
equals one in a reviewed GitHub tip). A refused result is rolled back with
``git reset --hard <old tip>``. The pre-check still runs first.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure
from ._lock_retry import READ_ONLY_ENV
from ._protected_paths import deny_text, path_rule_slugs, protected_hits, rule_slugs
from ._reviewed_refs import LOOKUP_FAILED_HINT, reviewed_lookup
from ._rule_exemption import ReviewedPaths, content_reviewed, lookup_by_slug
from .error_text import clean_git_error_text

__all__ = ["continue_guarded", "pick_guarded", "replay_guarded"]

_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SHOWN = 10


class _RebaseState(NamedTuple):
    orig_head: str
    head_ref: str | None
    git_dir: Path


def _refuse(detail: str) -> IdentityRefused:
    return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, detail)


def _git(repo: Repo, *args: str) -> str:
    try:
        return str(repo.git.execute(["git", *args], env=READ_ONLY_ENV))
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        raise _refuse(f"{detail}; refusing (fail closed)") from exc


def _head_ref(repo: Repo) -> str | None:
    """Full ref HEAD is attached to, or None when detached."""
    ref = _git(repo, "rev-parse", "--symbolic-full-name", "HEAD").strip()
    return None if ref == "HEAD" else ref


def _git_dir(repo: Repo) -> Path:
    git_dir = Path(_git(repo, "rev-parse", "--git-dir").strip())
    return git_dir if git_dir.is_absolute() else Path(str(repo.working_dir)) / git_dir


def _changed_to_head(repo: Repo, old_tip: str) -> list[str]:
    out = _git(
        repo, "diff-tree", "-r", "--no-renames", "--name-only", "-z", old_tip, "HEAD"
    )
    return [p for p in out.split("\0") if p]


def _reviewed(repo: Repo, paths: list[str]) -> ReviewedPaths:
    """*paths* with, per path, the slugs a reviewed tip has HEAD's entry in.

    Per rule: a path is reviewed through a slug of a rule protecting it only
    when that slug's tips explain its content; each rule honours its own slug.
    """
    result = ReviewedPaths(paths)
    owners = path_rule_slugs(repo, paths)
    if not owners:
        return result
    by_slug, complete = lookup_by_slug(repo, owners, reviewed_lookup)
    if not complete:  # a partial lookup exempts nothing
        result.hint = LOOKUP_FAILED_HINT
        return result
    result.reviewed_by = content_reviewed(repo, "HEAD", owners, by_slug)
    return result


def _verify(repo: Repo, old_tip: str) -> tuple[list[str], list[str], str]:
    """``(denied, flagged, hint)`` of the changed paths no reviewed tip explains."""
    seen: list[ReviewedPaths] = []

    def paths() -> ReviewedPaths:
        seen.append(_reviewed(repo, _changed_to_head(repo, old_tip)))
        return seen[-1]

    denied, flagged = protected_hits(repo, paths)
    return denied, flagged, seen[-1].hint if seen and denied else ""


def _rollback(repo: Repo, old_tip: str, expected_ref: str | None, label: str) -> str:
    """Reset the branch to *old_tip*; returns a sentence saying what happened."""
    manual = f"git reset --hard {old_tip}"
    try:
        if _head_ref(repo) != expected_ref:
            return (
                f"NOT rolled back (HEAD moved off its branch); run `{manual}` by hand"
            )
        repo.git.reset("--hard", old_tip)
    except IdentityRefused as exc:
        return f"rollback FAILED ({exc.hint}); run `{manual}` by hand"
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        return f"rollback FAILED ({detail}); run `{manual}` by hand"
    return f"HEAD was rolled back to {old_tip[:12]}, discarding the {label}"


def _guard(repo: Repo, old_tip: str, expected_ref: str | None, label: str) -> list[str]:
    """Flag warnings; raises ``IdentityRefused`` after rolling back a refused result."""
    try:
        denied, flagged, hint = _verify(repo, old_tip)
    except IdentityRefused as exc:
        note = _rollback(repo, old_tip, expected_ref, label)
        detail = f"{label} result could not be checked ({exc.hint}); {note}"
        raise _refuse(detail) from exc
    if denied:
        note = _rollback(repo, old_tip, expected_ref, label)
        text = (
            f"The {label} result touched protected paths; {note}. {deny_text(denied)}"
        )
        raise _refuse(f"{text} {hint}".strip())
    if flagged:
        shown = ", ".join(flagged[:_SHOWN])
        return [f"⚠️  Flagged: the {label} result touched protected path(s) ({shown})"]
    return []


def _finish(
    repo: Repo, result: str, old_tip: str, expected_ref: str | None, label: str
) -> str:
    if isinstance(result, ToolFailure):
        return result
    try:
        warnings = _guard(repo, old_tip, expected_ref, label)
    except IdentityRefused as refusal:
        return refusal.as_failure()
    return "\n".join([result, *warnings]) if warnings else result


def replay_guarded(
    repo: Repo,
    old_tip: str,
    expected_ref: str,
    label: str,
    run: Callable[[], str],
) -> str:
    """Run *run* (a replay that returns only on completion), then check its result.

    *old_tip* is the resolved tip of the replayed branch and *expected_ref* the
    full ref HEAD is on once it completes.
    """
    return _finish(repo, run(), old_tip, expected_ref, label)


def pick_guarded(repo: Repo, run: Callable[[], str]) -> str:
    """Like ``replay_guarded`` for a cherry-pick that commits, from HEAD as it is now."""
    if not rule_slugs(repo):
        return run()
    try:
        old_head = _git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}").strip()
        ref = _head_ref(repo)
    except IdentityRefused:  # unborn HEAD: no tip to compare or restore
        return run()
    return _finish(repo, run(), old_head, ref, "cherry-pick")


def _rebase_state(repo: Repo) -> _RebaseState | None:
    """The running rebase's pre-rebase tip and branch ref; None when no rule applies.

    Read from ``rebase-merge`` while it still exists (git removes it on finish).

    Raises:
        IdentityRefused: rules apply and the state is unreadable or malformed.
    """
    if not rule_slugs(repo):
        return None
    git_dir = _git_dir(repo)
    try:
        orig = (git_dir / "rebase-merge" / "orig-head").read_text("utf-8").strip()
        name = (git_dir / "rebase-merge" / "head-name").read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise _refuse(
            f"the pre-rebase tip is unreadable ({exc}); refusing (fail closed)"
        ) from exc
    if not _SHA.fullmatch(orig):
        raise _refuse("the pre-rebase tip is not a commit id; refusing (fail closed)")
    return _RebaseState(orig, None if name == "detached HEAD" else name, git_dir)


def _rebase_finished(git_dir: Path) -> bool:
    return (
        not (git_dir / "rebase-merge").exists()
        and not (git_dir / "rebase-apply").exists()
    )


def continue_guarded(repo: Repo, run: Callable[[], str]) -> str:
    """Run ``git rebase --continue`` (*run*); check the result once the rebase is over."""
    try:
        state = _rebase_state(repo)
    except IdentityRefused as refusal:
        return refusal.as_failure()
    result = run()
    if state is None or not _rebase_finished(state.git_dir):
        return result
    return _finish(repo, result, state.orig_head, state.head_ref, "rebase")
