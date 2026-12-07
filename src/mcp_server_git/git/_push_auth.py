"""One authentication mechanism for every GitHub HTTPS push path (issue #303).

When a remote's push URL is ``https://github.com/...`` and a server token
resolves, git runs with ``-c credential.helper=`` (clearing inherited helpers,
including a stale global one) followed by a helper that reads the token from
``MCP_GIT_PUSH_TOKEN``. The token is only placed in that one subprocess's
environment: never in argv, ``.git/config``, logs or output.
"""

import logging
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..identity import slug_from_url
from ..identity.broker import identity_for_target, strict_refusal
from ..identity.policy import is_strict
from ..identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused
from ..utils.git_import import Repo
from ._git_env import TOKEN_ENV_VAR, TOKEN_HELPER_VALUE
from ._github_token import resolve_github_token

logger = logging.getLogger(__name__)
IDENTITY_PREFIX = "identity:"

__all__ = [
    "CREDENTIAL_OVERRIDES",
    "TOKEN_ENV_VAR",
    "TOKEN_HELPER",
    "PushAuth",
    "configured_push_url",
    "is_github_https",
    "resolve_identity_auth",
    "resolve_push_auth",
    "run_push",
]

HELPER_RESET = "credential.helper="
TOKEN_HELPER = "credential.helper=" + TOKEN_HELPER_VALUE
CREDENTIAL_OVERRIDES = (HELPER_RESET, TOKEN_HELPER)

_SOURCE_LABELS = {"env": "GITHUB_TOKEN environment variable"}


@dataclass(frozen=True)
class PushAuth:
    """A resolved server token and where it came from (identity or env)."""

    token: str = field(repr=False)
    source: str

    def env(self) -> dict[str, str]:
        """Extra environment for the single authenticated git call."""
        return {TOKEN_ENV_VAR: self.token, "GIT_TERMINAL_PROMPT": "0"}

    def success_note(self) -> str:
        if self.source.startswith(IDENTITY_PREFIX):
            name = self.source.removeprefix(IDENTITY_PREFIX)
            return f"\n🔐 Used server GitHub token (identity token)\nidentity: {name}"
        return f"\n🔐 Used server GitHub token ({_SOURCE_LABELS[self.source]})"


def configured_push_url(repo: Repo, remote: str) -> str:
    """Return the remote's push URL: ``pushurl`` over ``url``.

    Read from config (not ``git remote get-url --push``) so the decision
    follows the configured URL rather than an ``insteadOf`` rewrite. When
    ``remote`` is not a configured remote but is itself a URL, it is returned.
    """
    try:
        remote_obj = repo.remote(remote)
    except ValueError:
        return remote if "://" in remote else ""
    url = getattr(remote_obj, "pushurl", None)
    if not isinstance(url, str):
        url = getattr(remote_obj, "url", None)
    return url if isinstance(url, str) else ""


def is_github_https(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == "github.com"


def resolve_identity_auth(url: str) -> PushAuth | None:
    """Identity token for a GitHub HTTPS URL; None when none is mapped.

    Raises:
        IdentityRefused: the identity map or env file is unusable
            (``IDENTITY_UNAVAILABLE``), or the identity is a GitHub App
            (App tokens need the async broker; git transport for them lands
            with the credential helper, never an ambient token).
    """
    if not is_github_https(url):
        return None
    slug = slug_from_url(url)
    identity = identity_for_target(slug)
    if identity is not None and identity.app is not None:
        raise IdentityRefused(
            IDENTITY_UNAVAILABLE,
            slug,
            identity.name,
            "GitHub App identities cannot use git transport yet (credential "
            "helper pending)",
        )
    if identity is not None and identity.token:
        logger.info("Git transport using identity %s", identity.name)
        return PushAuth(identity.token, f"{IDENTITY_PREFIX}{identity.name}")
    return None


def resolve_push_auth(repo: Repo, url: str) -> PushAuth | None:
    """Token auth for a GitHub HTTPS push URL, else None (system git as-is).

    Raises:
        IdentityRefused: strict mode and no identity applies to the push URL
            (``NO_AGENT_IDENTITY``), or the identity map or env file is
            unusable (``IDENTITY_UNAVAILABLE``).
    """
    auth = resolve_identity_auth(url)
    if auth is not None or not is_github_https(url):
        return auth
    resolved = resolve_github_token(repo)
    if resolved is None and is_strict():
        raise strict_refusal(slug_from_url(url))
    return PushAuth(*resolved) if resolved else None


def run_push(repo: Repo, args: list[str], auth: PushAuth | None) -> None:
    """Run ``git push`` through GitPython, with the per-call helper when authed."""
    if auth is None:
        repo.git.push(*args)
        return
    repo.git(c=list(CREDENTIAL_OVERRIDES)).push(*args, env=auth.env())
