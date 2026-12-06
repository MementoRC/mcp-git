"""Legacy server-token lookup for push auth (non-strict mode only, issue #362).

The repo ``.env`` read and the ``gh auth token`` subprocess are gone: neither
may hand the owner token to an agent. Identity tokens come from the broker
mapping in ``_push_auth``; this fallback is the ``GITHUB_TOKEN`` environment
variable, and only while ``[policy] strict`` is off.
"""

import os

from ..identity.policy import is_strict
from ..utils.git_import import Repo

__all__ = ["resolve_github_token"]


def resolve_github_token(repo: Repo) -> tuple[str, str] | None:
    """``(token, "env")`` from ``GITHUB_TOKEN``, or None (always None in strict)."""
    if is_strict():
        return None
    token = os.getenv("GITHUB_TOKEN")
    return (token, "env") if token else None
