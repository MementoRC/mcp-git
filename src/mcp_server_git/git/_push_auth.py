"""One authentication mechanism for every GitHub HTTPS network path (#303, #362).

A :class:`PushAuth` records WHICH identity authenticates a call and which
``owner/repo`` targets it may fetch a credential for; it never holds a token.
The token is resolved at request time by the credential helper (git child ->
Unix socket -> broker), so it never appears in argv, env, URLs, logs or output.
"""

import logging
from dataclasses import dataclass

from ..identity import slug_from_url
from ..identity.broker import LEGACY_IDENTITY, identity_for_target, strict_refusal
from ..identity.policy import is_strict
from ..identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused
from ..utils.git_import import Repo
from ._github_token import resolve_github_token
from ._remote_url import RemoteKind, classify_remote_url, refuse_embedded_secret
from ._transport_grant import transport_env

logger = logging.getLogger(__name__)
IDENTITY_PREFIX = "identity:"

__all__ = [
    "PushAuth",
    "configured_push_url",
    "is_github_https",
    "refuse_ungranted_push",
    "resolve_identity_auth",
    "resolve_push_auth",
    "run_push",
]

_SOURCE_LABELS = {"env": "GITHUB_TOKEN environment variable"}


@dataclass(frozen=True)
class PushAuth:
    """The identity (and bound repos) that authenticate one network git call."""

    source: str
    targets: tuple[str, ...] = ()

    @property
    def credential_identity(self) -> str:
        """Identity name the broker must hand back for this call."""
        if self.source.startswith(IDENTITY_PREFIX):
            return self.source.removeprefix(IDENTITY_PREFIX)
        return LEGACY_IDENTITY

    def success_note(self) -> str:
        if self.source.startswith(IDENTITY_PREFIX):
            name = self.source.removeprefix(IDENTITY_PREFIX)
            return (
                f"\n🔐 Authenticated via per-call credential helper (identity: {name})"
            )
        label = _SOURCE_LABELS[self.source]
        return f"\n🔐 Authenticated via per-call credential helper ({label})"


def configured_push_url(repo: Repo, remote: str) -> str:
    """Return the remote's push URL: ``pushurl`` over ``url``.

    Read from config (not ``git remote get-url --push``) so the decision
    follows the configured URL rather than an ``insteadOf`` rewrite. When
    ``remote`` is not a configured remote but is itself a URL, it is returned.
    """
    try:
        remote_obj = repo.remote(remote)
    except ValueError:
        # A literal URL: scheme form or scp-like (ref names, so remote names,
        # cannot contain ':').
        return remote if "://" in remote or ":" in remote else ""
    url = getattr(remote_obj, "pushurl", None)
    if not isinstance(url, str):
        url = getattr(remote_obj, "url", None)
    return url if isinstance(url, str) else ""


def is_github_https(url: str) -> bool:
    return classify_remote_url(url) is RemoteKind.HTTPS_GITHUB


def resolve_identity_auth(url: str) -> PushAuth | None:
    """Identity auth for a GitHub HTTPS URL; None when none is mapped.

    GitHub App identities qualify: their installation token is minted by the
    broker when the helper asks, never ambient.

    Raises:
        IdentityRefused: the identity map or env file is unusable
            (``IDENTITY_UNAVAILABLE``).
    """
    slug = slug_from_url(url) if is_github_https(url) else None
    if slug is None:
        return None
    identity = identity_for_target(slug)
    if identity is None or not (identity.app is not None or identity.token):
        return None
    refuse_embedded_secret(url)
    logger.info("Git transport using identity %s", identity.name)
    return PushAuth(f"{IDENTITY_PREFIX}{identity.name}", (slug,))


def resolve_push_auth(repo: Repo, url: str) -> PushAuth | None:
    """Auth for a GitHub HTTPS push URL, else None (system git as-is).

    Raises:
        IdentityRefused: strict mode and no identity applies to the push URL
            (``NO_AGENT_IDENTITY``), or the identity map or env file is
            unusable (``IDENTITY_UNAVAILABLE``).
    """
    auth = resolve_identity_auth(url)
    slug = slug_from_url(url) if is_github_https(url) else None
    if auth is not None or slug is None:
        return auth
    if resolve_github_token(repo) is None:
        if is_strict():
            raise strict_refusal(slug)
        return None
    return PushAuth("env", (slug,))


def refuse_ungranted_push(url: str) -> None:
    """Refuse a push that would run without the credential helper.

    Local paths and ``file://`` targets use no credentials, so they pass.

    Raises:
        IdentityRefused: strict mode is on or an identity applies to *url*
            (``IDENTITY_UNAVAILABLE``); non-strict unmapped repos pass.
    """
    if url and classify_remote_url(url) is RemoteKind.FILE:
        return
    slug = slug_from_url(url)  # any GitHub URL form, SSH included
    identity = identity_for_target(slug) if slug else None
    mapped = identity is not None and (identity.app is not None or identity.token)
    if is_strict() or mapped:
        raise IdentityRefused(
            IDENTITY_UNAVAILABLE,
            slug,
            None,
            "no credential grant for this transport; refusing to run without "
            "the per-call credential helper",
        )


def run_push(repo: Repo, args: list[str], auth: PushAuth | None) -> None:
    """Run ``git push`` through GitPython, with the credential helper when authed."""
    with transport_env(auth) as extra:
        repo.git.push(*args, **extra)
