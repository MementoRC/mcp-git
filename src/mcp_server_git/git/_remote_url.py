"""Classify a git remote URL and gate it in strict identity mode (#362, PR 1b).

Git's protocol policy (``protocol.ssh.allow=never`` from the env wrapper) is
authoritative in strict mode; this classifier only gives a friendlier,
typed refusal before git runs. Non-strict mode never refuses anything here.
"""

from collections.abc import Callable
from enum import StrEnum
from urllib.parse import urlsplit

from ..identity import slug_from_url
from ..identity.policy import is_strict
from ..identity.refusal import NO_AGENT_IDENTITY, IdentityRefused
from ..utils.git_import import GitCommandError, Repo

__all__ = [
    "RemoteKind",
    "classify_remote_url",
    "effective_remote_url",
    "ensure_strict_transport",
]

_SSH_SCHEMES = frozenset({"ssh", "git+ssh", "ssh+git"})
_HINT = (
    "Strict identity mode only allows HTTPS github.com remotes: switch the "
    "remote to HTTPS (https://github.com/<owner>/<repo>.git)"
)


class RemoteKind(StrEnum):
    HTTPS_GITHUB = "https-github"
    HTTPS_OTHER = "https-other"
    SSH = "ssh"
    FILE = "file"
    OTHER = "other"


def _is_scp_like(url: str) -> bool:
    """git's own rule: no ``://`` and a ``:`` before the first ``/``."""
    if "://" in url or ":" not in url:
        return False
    return "/" not in url or url.index(":") < url.index("/")


def classify_remote_url(url: str) -> RemoteKind:
    """Kind of *url* (scp-like ``git@host:o/r``, ``ssh://``, https, file/path)."""
    url = url.strip()
    if not url:
        return RemoteKind.OTHER
    if _is_scp_like(url):
        return RemoteKind.SSH
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "https":
        github = parts.hostname == "github.com"
        return RemoteKind.HTTPS_GITHUB if github else RemoteKind.HTTPS_OTHER
    if scheme in _SSH_SCHEMES:
        return RemoteKind.SSH
    if scheme in ("", "file"):
        return RemoteKind.FILE
    return RemoteKind.OTHER


def _probe(run: Callable[[], object]) -> str | None:
    try:
        return str(run()).strip() or None
    except GitCommandError:
        return None


def effective_remote_url(repo: Repo, remote: str, *, push: bool = False) -> str:
    """URL git will contact for *remote* (``insteadOf`` rewrites applied).

    ``git remote get-url`` for configured remotes; ``git ls-remote --get-url``
    (which also expands a literal URL, without contacting it) otherwise.
    """
    flags = ["--push"] if push else []
    return (
        _probe(lambda: repo.git.remote("get-url", *flags, remote))
        or _probe(lambda: repo.git.ls_remote("--get-url", remote))
        or remote
    )


def ensure_strict_transport(url: str) -> None:
    """Strict mode: refuse a network target that is not https github.com.

    Local paths and ``file://`` are allowed (no network, no credentials).

    Raises:
        IdentityRefused: ``NO_AGENT_IDENTITY`` with a "switch to HTTPS" hint.
    """
    if not is_strict():
        return
    if classify_remote_url(url) in (RemoteKind.HTTPS_GITHUB, RemoteKind.FILE):
        return
    raise IdentityRefused(NO_AGENT_IDENTITY, slug_from_url(url), None, _HINT)
