"""Nobody pushes to ``main`` or ``development`` (board oracle-git-configuration seq 84).

Applies to every repo and every identity. :func:`refuse_protected_push` runs at
the top of ``git_push`` before any transport (token push, system git, plain
GitPython), so no push path bypasses it. Every destination shape is covered:
an explicit branch, ``src:dst`` / ``+src:dst`` / ``HEAD:main`` refspecs, a
``:main`` delete, ``delete=True``, force variants, wildcard refspecs whose
destination can match, and the bare push (the active branch is the target, so a
local ``main`` or ``development`` is refused). Option-looking targets such as
``--all`` or ``--mirror`` are refused outright; a branch name never starts
with ``-``.
"""

from collections.abc import Callable
from fnmatch import fnmatchcase

from ..identity.refusal import PROTECTED_BRANCH_PUSH_REFUSED, IdentityRefused

__all__ = ["PUSH_REFUSAL_HINT", "PROTECTED_REFS", "refuse_protected_push"]

PROTECTED_REFS = ("refs/heads/development", "refs/heads/main")
PUSH_REFUSAL_HINT = (
    "Nobody pushes to main or development; open a PR to development "
    "(development PRs to main)."
)
_WILDCARDS = "*?["


def _destination(spec: str, active: Callable[[], str | None]) -> str | None:
    """The remote ref *spec* writes to (None when git itself will reject it)."""
    spec = spec.strip().removeprefix("+")
    dst = spec.split(":", 1)[1] if ":" in spec else spec
    if dst == "HEAD" and ":" not in spec:
        dst = active() or ""
    return dst or None


def _full_ref(dst: str) -> str:
    if dst.startswith("refs/"):
        return dst
    return "refs/" + dst if dst.startswith("heads/") else "refs/heads/" + dst


def _hits_protected(dst: str) -> bool:
    if dst == "HEAD":  # the remote's HEAD is its default branch
        return True
    ref = _full_ref(dst)
    if any(c in ref for c in _WILDCARDS):
        return any(fnmatchcase(p, ref) for p in PROTECTED_REFS)
    return ref in PROTECTED_REFS


def refuse_protected_push(
    branch: str | None,
    refspec: str | None,
    active: Callable[[], str | None],
    remote: str | None = None,
) -> None:
    """Refuse a push whose destination is ``main`` or ``development``.

    *branch*/*refspec* are the ``git_push`` arguments (either may itself hold a
    ``src:dst`` form); *active* yields the current branch (bare push, ``HEAD``).

    Raises:
        IdentityRefused: ``PROTECTED_BRANCH_PUSH_REFUSED``.
    """
    if remote is not None and remote.lstrip().startswith("-"):
        raise IdentityRefused(
            PROTECTED_BRANCH_PUSH_REFUSED,
            remote,
            None,
            f"Option-like remotes (--all, --mirror) are refused. {PUSH_REFUSAL_HINT}",
        )
    spec = refspec if refspec is not None else (branch or active())
    if spec is None:
        return
    if spec.lstrip().startswith("-"):
        raise IdentityRefused(
            PROTECTED_BRANCH_PUSH_REFUSED,
            spec,
            None,
            f"Option-like push targets are refused. {PUSH_REFUSAL_HINT}",
        )
    if spec.strip().removeprefix("+").endswith(":"):
        # ":" / "+:" / "src:" - git's "matching branches" shape pushes every
        # same-named branch, main and development included.
        raise IdentityRefused(
            PROTECTED_BRANCH_PUSH_REFUSED,
            spec,
            None,
            f"Matching-branches refspecs are refused. {PUSH_REFUSAL_HINT}",
        )
    dst = _destination(spec, active)
    if dst is not None and _hits_protected(dst):
        raise IdentityRefused(
            PROTECTED_BRANCH_PUSH_REFUSED, _full_ref(dst), None, PUSH_REFUSAL_HINT
        )
