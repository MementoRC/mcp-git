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


def _restore(repo: Repo, before: HeadState, landed: HeadState) -> str:
    manual = (
        f"git checkout {before.ref.removeprefix('refs/heads/')}"
        if before.ref
        else f"git checkout --detach {before.sha}"
    )
    try:
        if head_state(repo) != landed:
            return f"NOT restored (HEAD changed again); run `{manual}` by hand"
        if before.ref:
            repo.git.checkout(before.ref.removeprefix("refs/heads/"))
        else:
            repo.git.checkout("--detach", before.sha)
    except (GitCommandError, ValueError) as exc:
        detail = clean_git_error_text(getattr(exc, "stderr", None), "stderr")
        return f"restore FAILED ({detail or exc}); run `{manual}` by hand"
    return f"HEAD was restored to {before.sha[:12]}"


def verify_checkout(repo: Repo, sha: str, before: HeadState) -> ToolFailure | None:
    """None when HEAD is the checked *sha*; else restore *before* and refuse."""
    try:
        landed = head_state(repo)
    except GitCommandError as exc:
        detail = clean_git_error_text(exc.stderr, "stderr")
        hint = f"HEAD could not be verified after checkout ({detail}); refusing"
        return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, hint).as_failure()
    if landed.sha == sha:
        return None
    note = _restore(repo, before, landed)
    hint = (
        f"the ref moved between the protected-path check ({sha[:12]}) and the "
        f"checkout (HEAD landed on {landed.sha[:12]}); {note}. Retry the checkout."
    )
    return IdentityRefused(PROTECTED_PATH_REFUSED, None, None, hint).as_failure()
