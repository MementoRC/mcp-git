"""Paths that merge, rebase, cherry-pick and continue are about to bring in.

Feeds the protected-path check (``gated_call``). Every helper returns
repo-relative paths with renames counted on both sides (``--no-renames``), and
fails closed: a git error becomes ``IdentityRefused(PROTECTED_PATH_REFUSED)``.

Refs are resolved once (``resolve_commit`` / ``expand_pick_spec``) and the same
SHAs feed both the path check and the git command, so a ref that moves between
the check and the operation cannot smuggle in other commits.
"""

from pathlib import Path

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._lock_retry import READ_ONLY_ENV
from ._merge_result_paths import (
    DIR_RENAMES,
    changed_paths,
    merge_result_tree,
    pick_result_paths,
)
from ._protected_paths import rule_slugs, touches_protected
from ._reviewed_content import unreviewed_content_paths
from ._reviewed_refs import LOOKUP_FAILED_HINT, reviewed_lookup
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

_DIFF = ["--no-renames", "--name-only", "-z"]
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


def _refuse(detail: str) -> IdentityRefused:
    return IdentityRefused(
        PROTECTED_PATH_REFUSED,
        None,
        None,
        f"incoming paths could not be determined ({detail}); refusing (fail closed)",
    )


def _run(repo: Repo, *args: str) -> str:
    """Run a read-only git command, mapping failure to a refusal."""
    try:
        return str(repo.git.execute(["git", *args], env=READ_ONLY_ENV))
    except GitCommandError as exc:
        raise _refuse(clean_git_error_text(exc.stderr, "stderr")) from exc


def _split(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


def _diff(repo: Repo, *revs: str) -> list[str]:
    return _split(_run(repo, "diff", *_DIFF, "--end-of-options", *revs))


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


def _parents(repo: Repo, sha: str) -> list[str]:
    return _run(
        repo, "rev-list", "--parents", "-n", "1", "--end-of-options", sha
    ).split()[1:]


def commit_paths(repo: Repo, sha: str, mainline: int | None = None) -> list[str]:
    """Paths one commit changes (merge commits: against ``mainline`` or every parent)."""
    parents = _parents(repo, sha)
    if len(parents) < 2:
        return _split(
            _run(
                repo,
                "diff-tree",
                "-r",
                "--root",
                "--no-commit-id",
                *_DIFF,
                "--end-of-options",
                sha,
            )
        )
    if mainline is not None and 1 <= mainline <= len(parents):
        return _diff(repo, f"{sha}^{mainline}", sha)
    return sorted({p for parent in parents for p in _diff(repo, parent, sha)})


def _union(repo: Repo, shas: list[str], mainline: int | None = None) -> list[str]:
    return sorted({p for sha in shas for p in commit_paths(repo, sha, mainline)})


def cherry_pick_paths(repo: Repo, shas: list[str], mainline: int | None) -> list[str]:
    """Union of the changes of every commit in ``shas`` (from ``expand_pick_spec``).

    Plus what the picks do to HEAD's side (renames) when git can say.
    """
    try:
        head = resolve_commit(repo, "HEAD")
    except ValueError:  # unborn HEAD: nothing on HEAD's side to rename
        return _union(repo, shas, mainline)
    return sorted({*_union(repo, shas, mainline), *pick_result_paths(repo, head, shas)})


def _range_commit_paths(repo: Repo, sha: str) -> list[str]:
    """Paths one commit of an incoming range adds.

    A merge commit counts only what differs from ALL its parents (conflict
    resolutions, evil-merge content): its parents' own changes are covered by
    the parent commits when unreviewed, or exempt when reviewed.
    """
    if len(_parents(repo, sha)) < 2:
        return commit_paths(repo, sha)
    return _split(
        _run(
            repo,
            "diff-tree",
            "-c",
            "-r",
            "--no-commit-id",
            *_DIFF,
            "--end-of-options",
            sha,
        )
    )


class IncomingPaths(list[str]):
    """Paths, plus an optional ``hint`` the refusal text appends.

    ``exempt`` holds the paths only reviewed commits touch; ``tips`` the
    reviewed tips (locally present) they were reviewed through.
    """

    hint: str = ""
    exempt: frozenset[str] = frozenset()
    tips: tuple[str, ...] = ()


def _range_paths(repo: Repo, new_sha: str, *not_shas: str) -> list[str]:
    # --no-replace-objects: a locally forged refs/replace/<tip> must not rewrite
    # the ancestry the reviewed-tip exemption is computed from.
    revs = _run(
        repo, "--no-replace-objects", "rev-list", new_sha, "--not", *not_shas
    ).split()
    return sorted({p for sha in revs for p in _range_commit_paths(repo, sha)})


def incoming_commit_paths(repo: Repo, new_sha: str, tip_sha: str) -> list[str]:
    """Paths of the commits ``new_sha`` brings that ``tip_sha`` does not have.

    Strict first: ``rev-list new_sha --not tip_sha``. Only when those touch a
    protected path is GitHub asked (``reviewed_tips``) and the commits
    reachable from its ``development``/``main`` exempted: they went through a
    PR. A failed lookup exempts nothing and adds a hint. All arguments are
    resolved SHAs.
    """
    strict = _range_paths(repo, new_sha, tip_sha)
    if not strict or not touches_protected(repo, strict):
        return strict
    tips, complete = reviewed_lookup(repo, rule_slugs(repo))
    if not complete:  # a partial lookup exempts nothing: strict set + hint
        result = IncomingPaths(strict)
        result.hint = LOOKUP_FAILED_HINT
        return result
    result = IncomingPaths(
        _range_paths(repo, new_sha, tip_sha, *tips) if tips else strict
    )
    result.exempt = frozenset(strict) - frozenset(result)
    result.tips = tuple(tips)
    return result


def merge_paths(repo: Repo, new_sha: str, head_sha: str) -> list[str]:
    """``git_merge`` paths: the incoming commits' plus the merge result's.

    Paths only reviewed commits touch stay exempt in the merge result too.
    """
    incoming = incoming_commit_paths(repo, new_sha, head_sha)
    exempt = getattr(incoming, "exempt", frozenset())
    tree = merge_result_tree(repo, head_sha, new_sha)
    derived = changed_paths(repo, head_sha, tree) if tree else []
    held = [p for p in derived if p in exempt]
    stale = (
        unreviewed_content_paths(repo, tree, getattr(incoming, "tips", ()), held)
        if tree and held
        else set()
    )
    # Already-staged changes ride into the merge commit unchecked otherwise.
    staged = _split(_run(repo, "diff", "--cached", *_DIFF))
    result = IncomingPaths(
        sorted(
            {
                *incoming,
                *staged,
                *(p for p in derived if p not in exempt or p in stale),
            }
        )
    )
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
    """
    rev = tip if root or not upstream else f"{upstream}..{tip}"
    replayed = _union(repo, _run(repo, "rev-list", "--end-of-options", rev).split())
    if not new_base:
        return replayed
    incoming = incoming_commit_paths(repo, new_base, tip)
    result = IncomingPaths(sorted({*replayed, *incoming}))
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
    return _union(repo, shas)
