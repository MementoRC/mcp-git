"""Paths that merge, rebase, cherry-pick and continue are about to bring in.

Feeds the protected-path check (``gated_call``). Every helper returns
repo-relative paths with renames counted on both sides (``--no-renames``), and
fails closed: a git error becomes ``IdentityRefused(PROTECTED_PATH_REFUSED)``.

Refs are resolved once (``resolve_commit`` / ``expand_pick_spec``) and the same
SHAs feed both the path check and the git command, so a ref that moves between
the check and the operation cannot smuggle in other commits.

Reviewed exemptions are per rule (``_rule_exemption``). They are by ancestry
of the ORIGINAL commits: a reviewed commit replayed under a new SHA (rebased,
cherry-picked, re-signed) is not reachable from a reviewed tip and therefore
counts as unreviewed. That over-refusal is deliberate (owner decision, #378):
matching by patch-id or content would let an agent forge "the same" commit.
"""

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._gate_git_version import MIN_PICK_GIT, require_gate_git
from ._lock_retry import READ_ONLY_ENV
from ._merge_result_paths import (
    DIR_RENAMES,
    changed_paths,
    merge_result_tree,
    pick_result_paths,
)
from ._protected_paths import path_rule_slugs
from ._range_paths import (
    DIFF_NAMES,
    commit_paths,
    full_commit_shas,
    range_paths,
    refuse_incoming,
    run_git,
    split_z,
    union_paths,
)
from ._reviewed_refs import LOOKUP_FAILED_HINT, reviewed_lookup
from ._rule_exemption import (
    ReviewedPaths,
    content_reviewed,
    lookup_by_slug,
    range_reviewed,
)
from .error_text import clean_git_error_text

__all__ = [
    "DIR_RENAMES",
    "cherry_pick_paths",
    "commit_paths",
    "expand_pick_spec",
    "incoming_commit_paths",
    "merge_paths",
    "rebase_paths",
    "resolve_commit",
    "run_replaying",
    "sequencer_todo_paths",
]

_PICK_COMMANDS = {
    "pick",
    "p",
    "reword",
    "r",
    "edit",
    "e",
    "squash",
    "s",
    "fixup",
    "f",
    "revert",
}
_LABEL_COMMANDS = {"label", "l"}
_RESET_COMMANDS = {"reset", "t"}
_NO_COMMIT_COMMANDS = {
    "update-ref",
    "u",
    "break",
    "b",
    "noop",
}


_refuse = refuse_incoming
_run = run_git
_split = split_z


def _reject_option(ref: str) -> None:
    if ref.startswith("-"):
        raise ValueError(
            f"'{ref}' must not start with '-': it would be parsed as a git option"
        )


def resolve_commit(repo: Repo, ref: str) -> str:
    """The full SHA of the commit ``ref`` names, resolved once.

    Raises:
        ValueError: ``ref`` looks like an option or is not a commit-ish.
    """
    _reject_option(ref)
    try:
        out = repo.git.execute(
            ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
            env=READ_ONLY_ENV,
        )
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        raise ValueError(f"'{ref}' does not resolve to a commit ({detail})") from exc
    return str(out).strip()


def expand_pick_spec(repo: Repo, spec: str) -> list[str]:
    """Ordered (oldest first) commit SHAs a cherry-pick ``spec`` (commit or range) names.

    Raises:
        ValueError: ``spec`` looks like an option, is unresolvable or empty.
    """
    _reject_option(spec)
    if ".." not in spec:
        return [resolve_commit(repo, spec)]
    try:
        out = repo.git.execute(
            ["git", "rev-list", "--reverse", "--end-of-options", spec],
            env=READ_ONLY_ENV,
        )
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        raise ValueError(f"range '{spec}' could not be resolved ({detail})") from exc
    shas = str(out).split()
    if not shas:
        raise ValueError(f"range '{spec}' selects no commits")
    return shas


def run_replaying(repo: Repo, *args: str, env: dict[str, str] | None = None) -> str:
    """Run a history-replaying git command with directory renames set to conflict."""
    return str(repo.git.execute(["git", *DIR_RENAMES, *args], env=env))


def cherry_pick_paths(repo: Repo, shas: list[str], mainline: int | None) -> list[str]:
    """Union of the changes of every commit in ``shas`` (from ``expand_pick_spec``).

    Plus what the picks do to HEAD's side (renames). Refuses on a git too old
    for that preview (``require_gate_git``, git 2.40).
    """
    require_gate_git(repo, MIN_PICK_GIT, "cherry-pick")
    try:
        head = resolve_commit(repo, "HEAD")
    except ValueError:  # unborn HEAD: nothing on HEAD's side to rename
        return union_paths(repo, shas, mainline)
    return sorted(
        {*union_paths(repo, shas, mainline), *pick_result_paths(repo, head, shas)}
    )


class IncomingPaths(ReviewedPaths):
    """Paths, plus ``hint`` and per-rule ``reviewed_by`` (``ReviewedPaths``).

    ``exempt`` holds the protected paths reviewed through EVERY slug whose
    rules protect them; ``slug_tips`` each slug's reviewed tips (locally
    present), so later content checks stay per rule. ``tips`` is every slug's
    tips together (informational).
    """

    exempt: frozenset[str] = frozenset()
    tips: tuple[str, ...] = ()
    slug_tips: Mapping[str, tuple[str, ...]] = MappingProxyType({})


def incoming_commit_paths(repo: Repo, new_sha: str, tip_sha: str) -> list[str]:
    """Paths of the commits ``new_sha`` brings that ``tip_sha`` does not have.

    Strict first: ``rev-list new_sha --not tip_sha``. Only when those touch a
    protected path is GitHub asked (``reviewed_lookup``, once per slug); a
    path is reviewed through a slug when only commits reachable from that
    slug's ``development``/``main`` touch it (they went through a PR). Each
    rule then honours only its own slug. A failed lookup reviews nothing and
    adds a hint. All arguments are resolved SHAs.
    """
    strict = range_paths(repo, new_sha, tip_sha)
    owners = path_rule_slugs(repo, strict) if strict else {}
    if not owners:
        return strict
    by_slug, complete = lookup_by_slug(repo, owners, reviewed_lookup)
    result = IncomingPaths(strict)
    if not complete:  # a partial lookup exempts nothing: strict set + hint
        result.hint = LOOKUP_FAILED_HINT
        return result
    reviewed = range_reviewed(
        owners, by_slug, lambda tips: range_paths(repo, new_sha, tip_sha, *tips)
    )
    result.reviewed_by = MappingProxyType(reviewed)
    result.exempt = frozenset(p for p, s in owners.items() if reviewed.get(p) == s)
    result.tips = tuple(dict.fromkeys(t for tips in by_slug.values() for t in tips))
    result.slug_tips = MappingProxyType(by_slug)
    return result


def _derived_reviewed(
    repo: Repo, incoming: list[str], tree: str, derived: list[str]
) -> dict[str, frozenset[str]]:
    """Slugs each merge-result path stays reviewed through.

    Only slugs the incoming commits are reviewed through qualify, and only
    when the result's entry equals one of that slug's reviewed tips.
    """
    given = getattr(incoming, "reviewed_by", {})
    candidates = {p: given[p] for p in derived if given.get(p)}
    if not candidates:
        return {}
    by_slug = getattr(incoming, "slug_tips", {})
    return content_reviewed(repo, tree, candidates, by_slug)


def merge_paths(repo: Repo, new_sha: str, head_sha: str) -> list[str]:
    """``git_merge`` paths: the incoming commits' plus the merge result's.

    A path stays reviewed through a slug only if every source agrees: the
    incoming commits (``range_reviewed``), the merge result's content
    (``content_reviewed``), and it is not already staged.
    """
    require_gate_git(repo)
    incoming = incoming_commit_paths(repo, new_sha, head_sha)
    tree = merge_result_tree(repo, head_sha, new_sha)
    derived = changed_paths(repo, head_sha, tree) if tree else []
    from_result = _derived_reviewed(repo, incoming, tree or "", derived)
    # Already-staged changes ride into the merge commit unchecked otherwise.
    staged = set(_split(_run(repo, "diff", "--cached", *DIFF_NAMES)))
    in_result = set(derived)
    given = getattr(incoming, "reviewed_by", {})
    reviewed: dict[str, frozenset[str]] = {}
    for path, slugs in given.items():
        kept = from_result.get(path, frozenset()) if path in in_result else slugs
        if kept and path not in staged:
            reviewed[path] = kept
    result = IncomingPaths(sorted({*incoming, *staged, *derived}))
    result.reviewed_by = MappingProxyType(reviewed)
    result.hint = getattr(incoming, "hint", "")
    return result


def rebase_paths(
    repo: Repo,
    upstream: str | None,
    tip: str,
    root: bool,
    new_base: str | None = None,
) -> list[str]:
    """Paths a rebase brings: the commits it replays plus the new base's side.

    Replayed commits (``upstream..tip``) are checked one by one, so a protected
    file added and later removed inside the range still counts. The base side
    (``incoming_commit_paths(new_base, tip)``) counts too, except reviewed
    commits, so ``--onto`` cannot move a branch onto protected content.
    *upstream*, *tip* and *new_base* are resolved SHAs; *upstream* is the
    ``<upstream>`` positional (``target_branch``, or ``fork_point`` when
    rebasing ``--onto``). A root rebase has a base side only with *new_base*.
    Refuses on a git too old for the gate (``require_gate_git``).
    """
    require_gate_git(repo, operation="rebase")
    rev = tip if root or not upstream else f"{upstream}..{tip}"
    replayed = union_paths(
        repo, _run(repo, "rev-list", "--end-of-options", rev).split()
    )
    if not new_base:
        return replayed
    incoming = incoming_commit_paths(repo, new_base, tip)
    result = IncomingPaths(sorted({*replayed, *incoming}))
    replayed_set = set(replayed)  # replayed commits are never reviewed
    given = getattr(incoming, "reviewed_by", {})
    result.reviewed_by = MappingProxyType(
        {p: s for p, s in given.items() if p not in replayed_set}
    )
    result.hint = getattr(incoming, "hint", "")
    return result


def _git_dir(repo: Repo) -> Path:
    git_dir = Path(_run(repo, "rev-parse", "--git-dir").strip())
    return git_dir if git_dir.is_absolute() else Path(str(repo.working_dir)) / git_dir


def _todo_file(git_dir: Path, operation: str) -> Path:
    if operation == "rebase":
        return git_dir / "rebase-merge" / "git-rebase-todo"
    return git_dir / "sequencer" / "todo"


def _check_reset(rest: list[str], labels: set[str]) -> None:
    """``reset`` may only move to ``onto`` or a label defined earlier in the todo."""
    target = rest[0] if rest else ""
    if target == "onto" or target in labels or " ".join(rest[:2]) == "[new root]":
        return
    raise _refuse(f"todo 'reset {target}' is not onto or a defined label")


def _todo_sha(line: str, labels: set[str]) -> str | None:
    """The commit a todo line replays, or None for commands that replay none.

    *labels* collects the ``label`` names seen so far (``reset`` needs them).

    Raises:
        IdentityRefused: an unknown command (``exec`` included) or a ``reset``
            to anything but ``onto``/a defined label cannot be checked.
    """
    parts = line.split()
    if not parts or parts[0].startswith("#"):
        return None
    command, rest = parts[0], parts[1:]
    if command in _LABEL_COMMANDS:
        labels.update(rest[:1])
        return None
    if command in _RESET_COMMANDS:
        _check_reset(rest, labels)
        return None
    if command in _NO_COMMIT_COMMANDS:
        return None
    if command == "merge":  # merge -C <sha> <label>; a bare label has no commit
        flagged = [i for i, p in enumerate(rest[:-1]) if p in ("-C", "-c")]
        return rest[flagged[0] + 1] if flagged else None
    if command not in _PICK_COMMANDS:
        raise _refuse(f"todo command '{command}' cannot be checked")
    rest = [p for p in rest if not p.startswith("-")]
    return rest[0] if rest else None


def _read_todo(repo: Repo, operation: str) -> str:
    try:
        git_dir = _git_dir(repo)
        if operation == "rebase" and (git_dir / "rebase-apply").exists():
            raise IdentityRefused(
                PROTECTED_PATH_REFUSED,
                None,
                None,
                "a rebase-apply directory exists: an apply-backend rebase or "
                "git am cannot be checked, so continue it by hand",
            )
        todo = _todo_file(git_dir, operation)
        return todo.read_text("utf-8") if todo.is_file() else ""
    except (OSError, UnicodeDecodeError) as exc:
        raise _refuse(f"sequencer todo unreadable: {exc}") from exc


def _done_labels(repo: Repo, operation: str) -> set[str]:
    """Labels already defined by the rebase's executed commands (``done`` file).

    Missing or unreadable means none: a ``reset`` to them is then refused.
    """
    if operation != "rebase":
        return set()
    try:
        text = (_git_dir(repo) / "rebase-merge" / "done").read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    words = (line.split() for line in text.splitlines())
    return {w[1] for w in words if len(w) > 1 and w[0] in _LABEL_COMMANDS}


def sequencer_todo_paths(repo: Repo, operation: str) -> list[str]:
    """Paths of the commits still to be replayed by ``--continue``."""
    lines = _read_todo(repo, operation).splitlines()
    labels = _done_labels(repo, operation)
    shas = [s for line in lines if (s := _todo_sha(line, labels))]
    return union_paths(repo, full_commit_shas(repo, shas))
