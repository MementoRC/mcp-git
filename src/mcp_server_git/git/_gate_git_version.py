"""The git version the protected-path gate needs, probed once per process.

The merge gate previews the result with ``git merge-tree --write-tree``
(git 2.38); the cherry-pick gate previews each pick with
``merge-tree --write-tree --merge-base=<commit>`` (git 2.40). Without them
derived changes (a rename carrying an edit into a protected path) go unseen,
so when rules apply an older git is refused rather than checked partially
(owner decision, #378). Rebase and continue share the merge floor (2.38).
"""

import logging
import re
import shutil
import subprocess

from ..identity.env_policy import build_child_env
from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo, git
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = [
    "MIN_GATE_GIT",
    "MIN_PICK_GIT",
    "git_version",
    "require_gate_git",
    "reset_version_cache",
    "startup_git_report",
]

MIN_GATE_GIT = (2, 38)  # merge-tree --write-tree: merge, rebase, continue
MIN_PICK_GIT = (2, 40)  # merge-tree --merge-base=<commit>: cherry-pick
_VERSION = re.compile(r"(\d+)\.(\d+)")
_cached: tuple[int, int] | None = None


def _probe(repo: Repo) -> tuple[int, int]:
    """``(major, minor)`` of the git GitPython runs; ``(0, 0)`` when unknown."""
    try:
        out = str(repo.git.execute(["git", "--version"], env=READ_ONLY_ENV))
    except GitCommandError as exc:
        logger.debug("git --version: %s", clean_git_error_text(exc.stderr, "stderr"))
        return (0, 0)
    return _parse(out)


def git_version(repo: Repo) -> tuple[int, int]:
    """The cached git version (a failed probe is not cached: it is retried)."""
    global _cached
    if _cached is None:
        found = _probe(repo)
        if found == (0, 0):
            return found
        _cached = found
    return _cached


def _parse(text: str) -> tuple[int, int]:
    found = _VERSION.search(text)
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


def _gate_status(have: tuple[int, int]) -> str:
    if have < MIN_GATE_GIT:
        return "too old: merge, rebase, cherry-pick and continue refused under rules"
    if have < MIN_PICK_GIT:
        return "too old for cherry-pick (needs 2.40): refused under rules"
    return "ok for the protected-path gate"


def startup_git_report() -> str:
    """One line naming the git GitPython runs, its version and the gate's verdict.

    Logged once at server start so the owner can confirm which git is in use.
    """
    exe = str(getattr(git.Git, "GIT_PYTHON_GIT_EXECUTABLE", None) or "git")
    path = shutil.which(exe) or exe
    try:
        done = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=build_child_env(),
        )
        text = done.stdout.strip() or done.stderr.strip() or f"exit {done.returncode}"
    except (OSError, subprocess.SubprocessError) as exc:
        text = f"unavailable ({exc})"
    return f"git: {text} at {path} ({_gate_status(_parse(text))})"


def reset_version_cache() -> None:
    """Forget the probed version (tests only)."""
    global _cached
    _cached = None


def require_gate_git(
    repo: Repo, minimum: tuple[int, int] = MIN_GATE_GIT, operation: str = "merge"
) -> None:
    """Refuse unless git is at least *minimum* (default ``MIN_GATE_GIT``).

    Raises:
        IdentityRefused: ``PROTECTED_PATH_REFUSED`` naming the minimum version.
    """
    have = git_version(repo)
    if have >= minimum:
        return
    need = ".".join(map(str, minimum))
    shown = "unknown" if have == (0, 0) else ".".join(map(str, have))
    raise IdentityRefused(
        PROTECTED_PATH_REFUSED,
        None,
        None,
        f"git {shown} is too old for the protected-path check of {operation} "
        f"(its `git merge-tree` preview needs git {need}): upgrade git to {need} "
        "or newer; refusing (fail closed)",
    )
