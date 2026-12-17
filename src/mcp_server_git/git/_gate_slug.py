"""Resolve the ``owner/repo`` slug of a local repository for agent-gate checks.

Order: the ``origin`` remote, else the current branch's push remote
(``branch.<b>.pushRemote``, ``remote.pushDefault``, ``branch.<b>.remote``).
Each remote is tried with ``insteadOf`` rewrites applied and then as configured.
https, ssh:// and scp-like URLs all resolve. A linked worktree shares its
common dir's remotes, so it resolves like its main checkout.
"""

import logging

from ..identity import slug_from_url
from ..utils.git_import import GitCommandError, Repo
from ._remote_url import effective_remote_urls
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = ["repo_slug", "repo_slugs"]


def _config_values(repo: Repo, key: str) -> list[str]:
    try:
        return [v.strip() for v in repo.git.config("--get-all", key).splitlines()]
    except GitCommandError as exc:  # exit 1 = key not set
        logger.debug("config %s: %s", key, clean_git_error_text(exc.stderr, "stderr"))
        return []


def _branch_name(repo: Repo) -> str | None:
    try:
        return repo.active_branch.name
    except (TypeError, ValueError):
        return None


def _remote_names(repo: Repo) -> list[str]:
    names = ["origin"]
    branch = _branch_name(repo)
    keys = ["remote.pushDefault"]
    if branch:
        keys = [f"branch.{branch}.pushRemote", *keys, f"branch.{branch}.remote"]
    for key in keys:
        names.extend(v for v in _config_values(repo, key) if v and v not in names)
    return names


def _candidate_urls(repo: Repo, remote: str) -> list[str]:
    # Names come from the repo's own config, not from a caller: option-like
    # ones stay candidates (dropping one could hide a protected slug) and are
    # resolved behind --end-of-options.
    configured = _config_values(repo, f"remote.{remote}.url")
    if not configured:
        return []
    return [
        *effective_remote_urls(repo, remote, trusted=True),
        *effective_remote_urls(repo, remote, push=True, trusted=True),
        *configured,
    ]


def repo_slugs(repo: Repo) -> list[str]:
    """Every distinct ``owner/repo`` any candidate remote resolves to, in order.

    The gate checks them all: re-pointing ``origin`` at another repository
    must not hide the slug a second remote still carries.
    """
    names = _remote_names(repo)
    names += [r.name for r in repo.remotes if r.name not in names]
    slugs: list[str] = []
    for remote in names:
        for url in _candidate_urls(repo, remote):
            slug = slug_from_url(url)
            if slug and slug.lower() not in (s.lower() for s in slugs):
                slugs.append(slug)
    return slugs


def repo_slug(repo: Repo) -> str | None:
    """``owner/repo`` (as written in the remote URL) or None when unresolvable."""
    slugs = repo_slugs(repo)
    return slugs[0] if slugs else None
