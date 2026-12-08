"""Credential broker: the only place a GitHub token is chosen (issue #362).

Order: repo mapping, owner mapping, default identity, then (strict mode) a
``NO_AGENT_IDENTITY`` refusal. The legacy chain (``GITHUB_TOKEN``) exists only
when ``[policy] strict`` is off, and is never consulted in strict mode.
"""

import os

from .actor_guard import verify
from .app_tokens import app_credential
from .config import (
    IdentityError,
    RepoIdentity,
    config_path,
    identity_default,
    identity_for_owner,
    identity_for_slug,
)
from .credential import Credential
from .policy import is_strict
from .refusal import NO_AGENT_IDENTITY, IdentityRefused, unavailable

__all__ = ["identity_for_target", "resolve", "strict_refusal"]

LEGACY_IDENTITY = "legacy-env"
_NO_TOKEN_HINT = "GitHub token not configured. Set GITHUB_TOKEN environment variable."


def _strict_hint() -> str:
    """Hint naming the identity map actually in use (MCP_GIT_IDENTITIES or default)."""
    return (
        "Map the repo or owner to an identity, or mark a default identity, in "
        f"{config_path()}"
    )


def strict_refusal(target: str | None) -> IdentityRefused:
    return IdentityRefused(NO_AGENT_IDENTITY, target, None, _strict_hint())


def _mapped(target: str | None) -> RepoIdentity | None:
    if target is None:
        return None
    if "/" not in target:
        return identity_for_owner(target)
    return identity_for_slug(target) or identity_for_owner(target.split("/", 1)[0])


def identity_for_target(target: str | None) -> RepoIdentity | None:
    """Repo, owner, then default identity for *target*; None when none applies.

    Raises:
        IdentityRefused: ``IDENTITY_UNAVAILABLE`` for an invalid map or env file.
    """
    try:
        return _mapped(target) or identity_default()
    except IdentityError as exc:
        raise unavailable(exc, target) from exc


def _legacy(target: str | None) -> Credential:
    token = os.getenv("GITHUB_TOKEN")
    if not token:
        raise IdentityRefused(NO_AGENT_IDENTITY, target, None, _NO_TOKEN_HINT)
    return Credential.for_token(token, LEGACY_IDENTITY)


async def resolve(target: str | None) -> Credential:
    """Credential for *target* (``owner/repo``, a bare owner, or None).

    Raises:
        IdentityRefused: no identity applies in strict mode
            (``NO_AGENT_IDENTITY``), the chosen identity is unusable
            (``IDENTITY_UNAVAILABLE``), or it acts as an owner login
            (``OWNER_CREDENTIAL_REJECTED``, strict mode).
    """
    credential = await _select(target)
    await verify(credential, target)
    return credential


async def _select(target: str | None) -> Credential:
    identity = identity_for_target(target)
    if identity is not None and identity.app is not None:
        return await app_credential(identity, target)
    if identity is not None and identity.token:
        return Credential.for_token(identity.token, identity.name)
    if is_strict():
        raise strict_refusal(target)
    return _legacy(target)
