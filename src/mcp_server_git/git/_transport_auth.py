"""Credentials for non-push network ops: fetch, pull, clone, submodules (#362).

Strict mode: refuse non-HTTPS-GitHub remotes and unmapped GitHub repos.
Non-strict mode: a mapped repo authenticates through its identity (the same
per-call credential helper push uses); an unmapped repo returns ``None`` so git
falls through to the system helpers as before.

Every URL is expanded through git's ``insteadOf`` rules first: the credential
grant must name the repository git will actually ask the helper about.
"""

from urllib.parse import urlsplit

from ..identity import slug_from_url
from ..identity.broker import strict_refusal
from ..identity.policy import is_strict
from ..identity.refusal import (
    IDENTITY_UNAVAILABLE,
    MIXED_HOST_REFUSED,
    IdentityRefused,
)
from ..utils.git_import import Repo
from ._push_auth import (
    PushAuth,
    is_github_https,
    refuse_ungranted_push,
    resolve_identity_auth,
    resolve_push_auth,
)
from ._remote_url import (
    RemoteKind,
    classify_remote_url,
    effective_remote_url,
    effective_remote_urls,
    ensure_strict_transport,
)
from ._submodule_urls import collect_submodule_urls
from ._transport_grant import transport_env

__all__ = [
    "ensure_push_transport",
    "push_transport_auth",
    "remote_transport_auth",
    "submodule_transport_auth",
    "supplied_url_auth",
    "transport_env",
    "url_transport_auth",
]


def url_transport_auth(url: str) -> PushAuth | None:
    """Gate the effective *url* and return its identity auth (None: system git).

    Raises:
        IdentityRefused: strict mode and the URL is not https github.com
            (``NO_AGENT_IDENTITY``), or no identity maps to a GitHub repo.
    """
    ensure_strict_transport(url)
    auth = resolve_identity_auth(url)
    if auth is None and is_strict() and is_github_https(url):
        raise strict_refusal(slug_from_url(url))
    if auth is None and classify_remote_url(url) is RemoteKind.SSH:
        refuse_ungranted_push(url)  # a mapped repo never falls to ambient SSH keys
    return auth


def _merge(auths: list[PushAuth | None]) -> PushAuth | None:
    if len({a.source if a else None for a in auths}) > 1:
        raise IdentityRefused(
            IDENTITY_UNAVAILABLE,
            None,
            None,
            "targets map to different identities; one identity per call",
        )
    present = [a for a in auths if a is not None]
    if not present:
        return None
    targets = tuple(dict.fromkeys(t for a in present for t in a.targets))
    return PushAuth(present[0].source, targets)


def _other_https_host(urls: list[str]) -> str | None:
    """Host of the first non-GitHub HTTPS URL in *urls* (never userinfo)."""
    for url in urls:
        if classify_remote_url(url) is RemoteKind.HTTPS_OTHER:
            try:
                return urlsplit(url.strip()).hostname or "unknown"
            except ValueError:
                return "unknown"
    return None


def _refuse_mixed_host(auth: PushAuth | None, urls: list[str]) -> PushAuth | None:
    """Return *auth*; refuse when it would be granted next to a non-GitHub HTTPS URL.

    The grant's ``credential.helper=`` reset drops inherited helpers, so the
    non-GitHub host would fail later with git's own auth error.
    """
    host = _other_https_host(urls) if auth is not None else None
    if host is not None:
        raise IdentityRefused(
            MIXED_HOST_REFUSED,
            None,
            None,
            f"this operation also contacts non-GitHub HTTPS host {host}; the "
            "per-call GitHub credential would hide that host's own credentials. "
            "Run the operation separately for each host",
        )
    return auth


def supplied_url_auth(repo: Repo | None, url: str) -> PushAuth | None:
    """Auth for a caller-supplied *url*, after ``insteadOf`` expansion."""
    return url_transport_auth(effective_remote_url(repo, url))


def remote_transport_auth(repo: Repo, remote: str) -> PushAuth | None:
    """Auth for every URL git contacts for *remote* (``insteadOf`` applied)."""
    urls = effective_remote_urls(repo, remote)
    auths = [(u, url_transport_auth(u)) for u in urls]
    merged = _merge([a for u, a in auths if is_github_https(u)])
    return _refuse_mixed_host(merged, urls)


def ensure_push_transport(repo: Repo, remote: str) -> None:
    """Strict mode: refuse a push when any effective push URL is not https github."""
    if is_strict():
        for url in effective_remote_urls(repo, remote, push=True):
            ensure_strict_transport(url)


def push_transport_auth(
    repo: Repo, remote: str, configured_url: str
) -> PushAuth | None:
    """Strict transport check plus push auth for every effective push URL.

    A GitHub HTTPS effective URL is what git asks the helper about, so it
    decides the grant. Any other effective URL (a local rewrite) keeps the
    configured URL's decision, as before.
    """
    ensure_push_transport(repo, remote)
    urls = effective_remote_urls(repo, remote, push=True)
    decided = dict.fromkeys(u if is_github_https(u) else configured_url for u in urls)
    merged = _merge([resolve_push_auth(repo, u) for u in decided if is_github_https(u)])
    return _refuse_mixed_host(merged, urls)


def submodule_transport_auth(
    repo: Repo, paths: list[str] | None = None
) -> PushAuth | None:
    """One auth for the GitHub submodules of *repo* (relative and nested included).

    *paths* limits the check to the submodules a command will touch. A call
    carries a single identity, so submodules owned by different identities are
    refused.
    """
    urls = [effective_remote_url(repo, u) for u in collect_submodule_urls(repo, paths)]
    for url in urls:
        ensure_strict_transport(url)
    merged = _merge([url_transport_auth(u) for u in urls if is_github_https(u)])
    return _refuse_mixed_host(merged, urls)
