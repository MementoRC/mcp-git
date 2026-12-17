"""Classify a git remote URL and gate it in strict identity mode (#362, PR 1b).

Git's protocol policy (``protocol.ssh.allow=never`` from the env wrapper) is
authoritative in strict mode; this classifier only gives a friendlier,
typed refusal before git runs. Non-strict mode never refuses anything here.
"""

import sys
from collections.abc import Callable
from enum import StrEnum
from urllib.parse import urlsplit

from ..identity import slug_from_url
from ..identity.policy import is_strict
from ..identity.refusal import IDENTITY_UNAVAILABLE, NO_AGENT_IDENTITY, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.git_import import git as _gitpython
from ._operand_guard import refuse_option_like

__all__ = [
    "RemoteKind",
    "classify_remote_url",
    "effective_remote_url",
    "effective_remote_urls",
    "ensure_strict_transport",
    "refuse_embedded_secret",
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
    if sys.platform == "win32" and url[0].isalpha() and url[1:2] == ":":
        return False  # drive-letter path (C:/repo), which git treats as local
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


def _probe(run: Callable[[], object]) -> list[str]:
    try:
        return [ln.strip() for ln in str(run()).splitlines() if ln.strip()]
    except GitCommandError:
        return []


def effective_remote_urls(
    repo: Repo | None, remote: str, *, push: bool = False, trusted: bool = False
) -> list[str]:
    """Every URL git will contact for *remote* (``insteadOf`` rewrites applied).

    A remote may carry several ``url``/``pushurl`` values and git uses all of
    them. ``git remote get-url --all`` for configured remotes;
    ``git ls-remote --get-url`` (which also expands a literal URL, without
    contacting it) otherwise. *repo* ``None`` expands against global config only
    (a clone has no repository yet).

    *trusted* is for names read from the repository's own config (never
    caller-supplied): they are not refused for looking like options, because
    ``--end-of-options`` already keeps them operands.
    """
    if not trusted:
        refuse_option_like("remote", remote)
    runner = repo.git if repo is not None else _gitpython.Git()
    flags = ["--push"] if push else []
    configured = (
        _probe(
            lambda: runner.remote(
                "get-url", "--all", *flags, "--end-of-options", remote
            )
        )
        if repo is not None
        else []
    )
    return (
        configured
        or _probe(lambda: runner.ls_remote("--get-url", "--end-of-options", remote))
        or [remote]
    )


def effective_remote_url(repo: Repo | None, remote: str, *, push: bool = False) -> str:
    """The first URL of :func:`effective_remote_urls`."""
    return effective_remote_urls(repo, remote, push=push)[0]


def refuse_embedded_secret(url: str) -> None:
    """Refuse an https URL carrying a password: git would use it without the helper.

    Raises:
        IdentityRefused: ``IDENTITY_UNAVAILABLE`` (the message never echoes the URL).
    """
    if _is_scp_like(url.strip()):
        return
    try:
        password = urlsplit(url.strip()).password
    except ValueError:
        password = None
    if password:
        raise IdentityRefused(
            IDENTITY_UNAVAILABLE,
            slug_from_url(url),
            None,
            "the remote URL embeds credentials, which would bypass the per-call "
            "credential helper; remove them from the remote URL",
        )


def ensure_strict_transport(url: str) -> None:
    """Strict mode: refuse a network target that is not https github.com.

    Local paths and ``file://`` are allowed (no network, no credentials).

    Raises:
        IdentityRefused: ``NO_AGENT_IDENTITY`` with a "switch to HTTPS" hint.
    """
    if not is_strict():
        return
    refuse_embedded_secret(url)
    if classify_remote_url(url) in (RemoteKind.HTTPS_GITHUB, RemoteKind.FILE):
        return
    raise IdentityRefused(NO_AGENT_IDENTITY, slug_from_url(url), None, _HINT)
