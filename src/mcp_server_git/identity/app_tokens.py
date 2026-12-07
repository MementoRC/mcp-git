"""GitHub App installation credentials: mint, cache, single-flight (issue #362, PR 3).

Cache key ``(identity, installation_id)``; refresh with under 5 minutes left.
Concurrent resolves for one identity share one mint (an ``asyncio.Lock`` per
key). TODO(PR 2): ``actor_guard`` verifies App identities via ``GET /app``.
"""

import asyncio
from datetime import UTC, datetime, timedelta

from .app_api import Ctx, lookup_installation, mint_token
from .app_jwt import build_app_jwt
from .config import AppSpec, RepoIdentity
from .credential import Credential
from .refusal import IDENTITY_UNAVAILABLE, IdentityRefused

__all__ = ["app_credential", "reset_app_caches"]

REFRESH_MARGIN = timedelta(minutes=5)

_tokens: dict[tuple[str, int], Credential] = {}
_installations: dict[tuple[str, str], int] = {}
_locks: dict[tuple[str, str], asyncio.Lock] = {}


def _now() -> datetime:
    return datetime.now(UTC)


def reset_app_caches() -> None:
    _tokens.clear()
    _installations.clear()
    _locks.clear()


def _fresh(cred: Credential | None) -> Credential | None:
    if cred and cred.expires_at and cred.expires_at - _now() > REFRESH_MARGIN:
        return cred
    return None


def _sign(app: AppSpec, ctx: Ctx) -> str:
    try:
        key = app.private_key_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        hint = f"private key {app.private_key_file} missing or unreadable"
        raise ctx.refuse(IDENTITY_UNAVAILABLE, hint) from None
    try:
        return build_app_jwt(app.app_id, key)
    except Exception as exc:  # PyJWT / cryptography raise assorted key errors
        hint = f"cannot sign App JWT ({type(exc).__name__}): invalid private key"
        raise ctx.refuse(IDENTITY_UNAVAILABLE, hint) from None


async def _installation_id(
    app: AppSpec, app_jwt: str, target: str | None, ctx: Ctx
) -> int:
    if app.installation_id is not None:
        return app.installation_id
    if not target:
        hint = "no target owner to look up the App installation; set installation_id"
        raise ctx.refuse(IDENTITY_UNAVAILABLE, hint)
    key = (ctx.identity, target.lower())
    if key not in _installations:
        owner, _, repo = target.partition("/")
        _installations[key] = await lookup_installation(
            app_jwt, owner, repo or None, ctx
        )
    return _installations[key]


async def _credential(app: AppSpec, target: str | None, ctx: Ctx) -> Credential:
    app_jwt = _sign(app, ctx)
    iid = await _installation_id(app, app_jwt, target, ctx)
    key = (ctx.identity, iid)
    cached = _fresh(_tokens.get(key))
    if cached:
        return cached
    owner = (target or str(iid)).partition("/")[0]
    _tokens[key] = await mint_token(app_jwt, iid, owner, ctx)
    return _tokens[key]


async def app_credential(identity: RepoIdentity, target: str | None) -> Credential:
    """Installation-token credential for an App *identity*.

    Raises:
        IdentityRefused: ``IDENTITY_UNAVAILABLE`` (network, bad key, 401) or
            ``NO_AGENT_IDENTITY`` (App not installed or suspended).
    """
    app = identity.app
    ctx = Ctx(target, identity.name)
    if app is None:
        raise IdentityRefused(IDENTITY_UNAVAILABLE, target, identity.name, "not an App")
    scope = str(app.installation_id) if app.installation_id else (target or "")
    lock = _locks.setdefault((identity.name, scope.lower()), asyncio.Lock())
    async with lock:
        return await _credential(app, target, ctx)
