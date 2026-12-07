"""Credentials for non-push network ops: fetch, pull, clone, submodules (#362).

Strict mode: refuse non-HTTPS-GitHub remotes and unmapped GitHub repos.
Non-strict mode: a mapped repo authenticates with its identity token (the same
per-call mechanism push uses); an unmapped repo returns ``None`` so git falls
through to the system helpers as before. PART 2 replaces the per-call token
with the credential helper, which resolves per request.
"""

from ..identity import slug_from_url
from ..identity.broker import strict_refusal
from ..identity.policy import is_strict
from ..identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ._push_auth import PushAuth, is_github_https, resolve_identity_auth
from ._remote_url import effective_remote_url, ensure_strict_transport

__all__ = [
    "auth_kwargs",
    "ensure_push_transport",
    "remote_transport_auth",
    "submodule_transport_auth",
    "url_transport_auth",
]


def auth_kwargs(auth: PushAuth | None) -> dict[str, dict[str, str]]:
    """Per-call ``env=`` kwarg for GitPython (empty when there is no auth)."""
    return {"env": auth.env()} if auth is not None else {}


def url_transport_auth(url: str) -> PushAuth | None:
    """Gate *url* and return its identity auth (None: system git as-is).

    Raises:
        IdentityRefused: strict mode and the URL is not https github.com
            (``NO_AGENT_IDENTITY``), or no identity maps to a GitHub repo.
    """
    ensure_strict_transport(url)
    auth = resolve_identity_auth(url)
    if auth is None and is_strict() and is_github_https(url):
        raise strict_refusal(slug_from_url(url))
    return auth


def remote_transport_auth(repo: Repo, remote: str) -> PushAuth | None:
    """Auth for the URL git contacts for *remote* (``insteadOf`` applied)."""
    return url_transport_auth(effective_remote_url(repo, remote))


def ensure_push_transport(repo: Repo, remote: str) -> None:
    """Strict mode: refuse a push whose effective push URL is not https github.com."""
    if is_strict():
        ensure_strict_transport(effective_remote_url(repo, remote, push=True))


def _submodule_urls(repo: Repo) -> list[str]:
    try:
        out = repo.git.config("--file", ".gitmodules", "--get-regexp", r"\.url$")
    except GitCommandError:
        return []  # no .gitmodules, or no submodule urls
    return [line.split(None, 1)[1] for line in out.splitlines() if " " in line]


def submodule_transport_auth(repo: Repo) -> PushAuth | None:
    """One auth for every GitHub submodule URL of *repo* (``.gitmodules``).

    A single per-call token cannot serve submodules owned by different
    identities, so a mix is refused until the credential helper lands.
    """
    urls = _submodule_urls(repo)
    for url in urls:
        ensure_strict_transport(url)
    auths = [url_transport_auth(u) for u in urls if is_github_https(u)]
    sources = {a.source if a else None for a in auths}
    if len(sources) > 1:
        raise IdentityRefused(
            IDENTITY_UNAVAILABLE,
            None,
            None,
            "submodules map to different identities; one credential per call "
            "until the credential helper lands",
        )
    return next((a for a in auths if a is not None), None)
