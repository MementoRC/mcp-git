"""Post-condition for a checkout that git resolved by name.

``git checkout <branch>`` re-resolves the name, so a ref moved between the
protected-path check and the checkout lands HEAD on commits nobody checked.
After the checkout HEAD must equal the checked SHA; otherwise the previous
HEAD is restored (only when nothing else moved HEAD meanwhile, like the
post-rebase rollback) and ``PROTECTED_PATH_REFUSED`` is returned.
"""

from typing import NamedTuple

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

__all__ = ["HeadState", "head_state", "verify_checkout"]


class HeadState(NamedTuple):
    sha: str
    ref: str | None  # full ref HEAD is attached to; None when detached


def _out(repo: Repo, *args: str) -> str:
    return str(repo.git.execute(["git", *args], env=READ_ONLY_ENV)).strip()


def head_state(repo: Repo) -> HeadState:
    sha = _out(repo, "rev-parse", "--verify", "HEAD")
    ref = _out(repo, "rev-parse", "--symbolic-full-name", "HEAD")
    return HeadState(sha, None if ref == "HEAD" else ref)


def _ref_sha(repo: Repo, ref: str) -> str:
    return _out(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


def _restore_args(repo: Repo, before: HeadState) -> tuple[list[str], str]:
    """``(checkout args, note)`` that put HEAD back on ``before.sha`` exactly.

    The branch is re-attached only while it still sits on ``before.sha``; a
    branch that advanced meanwhile is never followed (HEAD is detached at the
    recorded SHA instead).
    """
    if before.ref:
        name = before.ref.removeprefix("refs/heads/")
        if _ref_sha(repo, before.ref) == before.sha:
            return [name], f"HEAD was restored to {name} at {before.sha[:12]}"
        note = f"{name} advanced meanwhile; HEAD is detached at {before.sha[:12]}"
        return ["--detach", before.sha], note
    return ["--detach", before.sha], f"HEAD was restored to {before.sha[:12]}"


def _restore(repo: Repo, before: HeadState, landed: HeadState | None) -> str:
    """Put HEAD back on *before*; with *landed* only while HEAD is still there."""
    manual = f"git checkout --detach {before.sha}"
    try:
        if landed is not None and head_state(repo) != landed:
            return f"NOT restored (HEAD changed again); run `{manual}` by hand"
        args, note = _restore_args(repo, before)
        repo.git.checkout(*args)
    except (GitCommandError, ValueError) as exc:
        detail = clean_git_error_text(getattr(exc, "stderr", None), "stderr")
        return f"restore FAILED ({detail or exc}); run `{manual}` by hand"
    return note


def verify_checkout(repo: Repo, sha: str, before: HeadState) -> ToolFailure | None:
    """None when HEAD is the checked *sha*; else restore *before* and refuse."""
    try:
        landed = head_state(repo)
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        note = _restore(repo, before, None)  # HEAD is unknown: restore unguarded
        hint = f"HEAD could not be verified after checkout ({detail}); {note}; refusing"
        return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, hint).as_failure()
    if landed.sha == sha:
        return None
    note = _restore(repo, before, landed)
    hint = (
        f"the ref moved between the protected-path check ({sha[:12]}) and the "
        f"checkout (HEAD landed on {landed.sha[:12]}); {note}. Retry the checkout."
    )
    return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, hint).as_failure()
