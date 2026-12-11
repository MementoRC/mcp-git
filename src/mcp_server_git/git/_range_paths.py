"""Paths a set of commits changes, computed in bulk for the protected-path gate.

One ``git diff-tree --stdin`` pass covers a whole commit list, however long
(no cap: a cap would either fail open or refuse legitimate work). Renames count
on both sides (``--no-renames``); root commits list every path (``--root``).
Merge commits:

- ``-c`` (incoming ranges): only the paths that differ from ALL parents
  (conflict resolutions, evil-merge content). The parents' own changes are
  covered by the parent commits when unreviewed, or exempt when reviewed.
- ``-m`` (replayed or picked commits): the union of the diffs against every
  parent.

Every git failure becomes ``IdentityRefused(PROTECTED_PATH_REFUSED)``.
"""

import re
import tempfile
from collections.abc import Iterable

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._lock_retry import READ_ONLY_ENV
from .error_text import clean_git_error_text

__all__ = [
    "DIFF_NAMES",
    "commit_paths",
    "full_commit_shas",
    "range_paths",
    "refuse_incoming",
    "run_git",
    "split_z",
    "union_paths",
]

DIFF_NAMES = ["--no-renames", "--name-only", "-z"]
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def refuse_incoming(detail: str) -> IdentityRefused:
    return IdentityRefused(
        PROTECTED_PATH_REFUSED,
        None,
        None,
        f"incoming paths could not be determined ({detail}); refusing (fail closed)",
    )


def run_git(repo: Repo, *args: str) -> str:
    """Run a read-only git command, mapping failure to a refusal."""
    try:
        return str(repo.git.execute(["git", *args], env=READ_ONLY_ENV))
    except GitCommandError as exc:
        raise refuse_incoming(clean_git_error_text(exc.stderr, "stderr")) from exc


def _run_fed(repo: Repo, args: list[str], lines: Iterable[str]) -> str:
    """Like ``run_git`` with *lines* on stdin (a real file: no argv length limit)."""
    with tempfile.TemporaryFile() as feed:
        feed.write("".join(f"{line}\n" for line in lines).encode("utf-8"))
        feed.seek(0)
        try:
            out = repo.git.execute(["git", *args], env=READ_ONLY_ENV, istream=feed)
        except GitCommandError as exc:
            detail = clean_git_error_text(exc.stderr, "stderr")
            raise refuse_incoming(detail) from exc
    return str(out)


def split_z(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


def _bulk(repo: Repo, shas: list[str], merges: str) -> set[str]:
    """Union of the paths of *shas* (full SHAs); *merges* is ``-c`` or ``-m``."""
    if not shas:
        return set()
    out = _run_fed(
        repo,
        ["diff-tree", "--stdin", "-r", "--root", "--no-commit-id", merges, *DIFF_NAMES],
        shas,
    )
    return set(split_z(out))


def full_commit_shas(repo: Repo, names: list[str]) -> list[str]:
    """Full SHAs of the commits *names* (possibly abbreviated) name, in one call."""
    if not names:
        return []
    out = _run_fed(
        repo,
        ["cat-file", "--batch-check=%(objectname) %(objecttype)"],
        (f"{name}^{{commit}}" for name in names),
    )
    shas: list[str] = []
    for name, line in zip(names, out.splitlines(), strict=False):
        sha, _, kind = line.partition(" ")
        if kind != "commit" or not _SHA.fullmatch(sha):
            raise refuse_incoming(f"'{name}' is not a commit: {line}")
        shas.append(sha)
    if len(shas) != len(names):
        raise refuse_incoming("commit lookup returned too few lines")
    return shas


def _parents(repo: Repo, sha: str) -> list[str]:
    return run_git(
        repo, "rev-list", "--parents", "-n", "1", "--end-of-options", sha
    ).split()[1:]


def _diff(repo: Repo, *revs: str) -> list[str]:
    return split_z(run_git(repo, "diff", *DIFF_NAMES, "--end-of-options", *revs))


def commit_paths(repo: Repo, sha: str, mainline: int | None = None) -> list[str]:
    """Paths one commit changes (merge commits: against ``mainline`` or every parent)."""
    parents = _parents(repo, sha)
    if len(parents) < 2:
        return sorted(_bulk(repo, [sha], "-m"))
    if mainline is not None and 1 <= mainline <= len(parents):
        return _diff(repo, f"{sha}^{mainline}", sha)
    return sorted({p for parent in parents for p in _diff(repo, parent, sha)})


def union_paths(repo: Repo, shas: list[str], mainline: int | None = None) -> list[str]:
    """Union of ``commit_paths`` over *shas* (full SHAs).

    Without *mainline* this is a single bulk pass (``-m``: a merge counts its
    diff against every parent); with one, commit by commit.
    """
    if mainline is None:
        return sorted(_bulk(repo, shas, "-m"))
    return sorted({p for sha in shas for p in commit_paths(repo, sha, mainline)})


def range_paths(repo: Repo, new_sha: str, *not_shas: str) -> list[str]:
    """Paths the commits ``new_sha`` reaches but none of *not_shas* do add.

    A merge commit counts only what differs from ALL its parents (``-c``).
    """
    # --no-replace-objects: a locally forged refs/replace/<tip> must not rewrite
    # the ancestry the reviewed-tip exemption is computed from.
    revs = run_git(
        repo, "--no-replace-objects", "rev-list", new_sha, "--not", *not_shas
    ).split()
    return sorted(_bulk(repo, revs, "-c"))
