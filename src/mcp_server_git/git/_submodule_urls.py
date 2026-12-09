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


def _local_override(repo: Repo, name: str) -> str | None:
    """The URL of an initialized submodule in ``.git/config``, which git prefers."""
    try:
        return repo.git.config("--get", f"submodule.{name}.url").strip() or None
    except GitCommandError:
        return None


def _entries(repo: Repo) -> list[tuple[str, str]]:
    """``(path, url)`` for every submodule, the URL git will actually use.

    ``.gitmodules`` supplies the advertised URL; an initialized submodule's
    ``.git/config`` URL overrides it.
    """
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
    return [
        (paths.get(name, name), _local_override(repo, name) or url)
        for name, url in urls.items()
    ]


def default_remote_url(repo: Repo) -> str:
    """Remote URL git resolves relative submodule URLs against.

    The current branch's tracked remote, else ``origin`` (git's own rule).
    """
    remote = "origin"
    try:
        tracked = repo.git.config("--get", f"branch.{repo.active_branch.name}.remote")
        remote = tracked.strip() or remote
    except (GitCommandError, TypeError):  # no tracking config, or detached HEAD
        pass
    return effective_remote_url(repo, remote)


def _selected(path: str, paths: list[str] | None) -> bool:
    if not paths:
        return True
    return any(
        path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in paths
    )


def _child_repo(root: Path, path: str) -> Repo | None:
    child = root / path
    if not (child / ".gitmodules").is_file():
        return None
    try:
        return Repo(child)
    except InvalidGitRepositoryError:
        return None


def collect_submodule_urls(
    repo: Repo,
    paths: list[str] | None = None,
    base: str | None = None,
    depth: int = 0,
) -> list[str]:
    """Absolute URLs of *repo*'s submodules and of their checked-out submodules.

    *paths* (top level only) keeps just the submodules a command will touch.
    """
    base = base or default_remote_url(repo)
    root = Path(repo.working_dir or ".")
    urls: list[str] = []
    for path, raw in _entries(repo):
        if depth == 0 and not _selected(path, paths):
            continue
        url = resolve_submodule_url(raw, base)
        urls.append(url)
        child = _child_repo(root, path) if depth < MAX_DEPTH else None
        if child is not None:
            urls += collect_submodule_urls(child, None, url, depth + 1)
    return urls
