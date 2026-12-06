"""Per-repo GitHub identities: token, GPG key and author per mapped repo (#340).

The credential broker, typed refusals and policy live in the ``broker``,
``refusal`` and ``policy`` submodules (#362).
"""

from .config import (
    IdentityError,
    RepoIdentity,
    identity_default,
    identity_for_owner,
    identity_for_slug,
)
from .context import current_identity, current_target, identity_scope, use_identity
from .refusal import IDENTITY_UNAVAILABLE, NO_AGENT_IDENTITY, IdentityRefused
from .resolve import identity_for_repo, slug_from_url

__all__ = [
    "IDENTITY_UNAVAILABLE",
    "NO_AGENT_IDENTITY",
    "IdentityError",
    "IdentityRefused",
    "RepoIdentity",
    "current_identity",
    "current_target",
    "identity_default",
    "identity_for_owner",
    "identity_for_repo",
    "identity_for_slug",
    "identity_scope",
    "slug_from_url",
    "use_identity",
]
