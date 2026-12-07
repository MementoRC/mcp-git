"""Effective URLs of a repo's submodules, relative ones resolved, nested ones scanned.

A relative submodule URL (``../lib.git``) is resolved by git against the
superproject's remote, so it carries the superproject's host and owner and must
get the same identity checks as an absolute one. Submodules already checked out
are scanned recursively for their own ``.gitmodules`` (nested submodules).
"""

from pathlib import Path

from ..utils.git_import import GitCommandError, InvalidGitRepositoryError, Repo
from ._remote_url import effective_remote_url

__all__ = ["collect_submodule_urls", "resolve_submodule_url"]

MAX_DEPTH = 8
_ENTRY_REGEX = r"^submodule\..*\.(url|path)$"


def resolve_submodule_url(url: str, base: str) -> str:
    """Resolve a ``./`` or ``../`` submodule *url* against the *base* remote URL."""
    if not url.startswith(("./", "../")):
        return url
    parent = base.rstrip("/")
    while True:
        if url.startswith("./"):
            url = url[2:]
        elif url.startswith("../"):
            url = url[3:]
            parent = parent.rpartition("/")[0]
        else:
            return f"{parent}/{url}"


def _entries(repo: Repo) -> list[tuple[str, str]]:
    """``(path, url)`` for every submodule in the worktree's ``.gitmodules``."""
    try:
        out = repo.git.config("--file", ".gitmodules", "--get-regexp", _ENTRY_REGEX)
    except GitCommandError:
        return []  # no .gitmodules, or no submodule entries
    urls: dict[str, str] = {}
    paths: dict[str, str] = {}
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        name, _, field = key.removeprefix("submodule.").rpartition(".")
        (urls if field == "url" else paths)[name] = value
    return [(paths.get(name, name), url) for name, url in urls.items()]


def _child_repo(root: Path, path: str) -> Repo | None:
    child = root / path
    if not (child / ".gitmodules").is_file():
        return None
    try:
        return Repo(child)
    except InvalidGitRepositoryError:
        return None


def collect_submodule_urls(
    repo: Repo, base: str | None = None, depth: int = 0
) -> list[str]:
    """Absolute URLs of *repo*'s submodules and of their checked-out submodules."""
    base = base or effective_remote_url(repo, "origin")
    root = Path(repo.working_dir or ".")
    urls: list[str] = []
    for path, raw in _entries(repo):
        url = resolve_submodule_url(raw, base)
        urls.append(url)
        child = _child_repo(root, path) if depth < MAX_DEPTH else None
        if child is not None:
            urls += collect_submodule_urls(child, url, depth + 1)
    return urls
