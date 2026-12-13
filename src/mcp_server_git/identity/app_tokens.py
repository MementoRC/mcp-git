"""GitHub App installation credentials: mint, cache, single-flight (issue #362, PR 3).

Cache key ``(identity, app_id, installation_id, repo)``; refresh with under 5
minutes left. A repo target gets a token restricted to that repository.
Concurrent resolves for one target share one mint (an ``asyncio.Lock`` per
target). App tokens are never owners, so ``actor_guard`` skips them; a 401 on
one evicts it (:func:`evict_token`) so the next call re-mints.
"""

import asyncio
import threading
from datetime import UTC, datetime, timedelta

from .app_api import Ctx, lookup_installation, mint_token
from .app_jwt import build_app_jwt
from .config import AppSpec, RepoIdentity, on_map_reload
from .credential import Credential
from .refusal import IDENTITY_UNAVAILABLE, NO_AGENT_IDENTITY, IdentityRefused

__all__ = ["app_credential", "evict_token", "reset_app_caches"]

REFRESH_MARGIN = timedelta(minutes=5)

# Keys carry app_id so a re-pointed identity never reuses another App's state.
# Tokens are scoped to one repository when the target names one, so the repo is
# part of the key; the lock key is the target, which has the same granularity.
_tokens: dict[tuple[str, int, int, str], Credential] = {}
# Guards every _tokens access: evict_token runs on the credential server thread.
_tokens_lock = threading.Lock()
_installations: dict[tuple[str, int, str], int] = {}
_locks: dict[tuple[str, int, str, int], asyncio.Lock] = {}


def _now() -> datetime:
    return datetime.now(UTC)


def reset_app_caches() -> None:
    with _tokens_lock:
        _tokens.clear()
    _installations.clear()
    _locks.clear()


def _invalidate_on_reload() -> None:
    """identities.toml changed: minted tokens and installation ids may be stale."""
    with _tokens_lock:
        _tokens.clear()
    _installations.clear()


on_map_reload(_invalidate_on_reload)


def evict_token(fingerprint: str) -> bool:
    """Drop cached App tokens with *fingerprint* (after a 401). True if any."""
    with _tokens_lock:  # erase runs on the server thread, mints on other loops
        stale = [k for k, c in _tokens.items() if c.fingerprint == fingerprint]
        for key in stale:
            del _tokens[key]
    return bool(stale)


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
    key = (ctx.identity, app.app_id, target.lower())
    if key not in _installations:
        owner, _, repo = target.partition("/")
        _installations[key] = await lookup_installation(
            app_jwt, owner, repo or None, ctx
        )
    return _installations[key]


async def _mint(
    app: AppSpec, app_jwt: str, iid: int, target: str | None, ctx: Ctx
) -> Credential:
    owner, _, repo = (target or str(iid)).partition("/")
    cred = await mint_token(app_jwt, iid, owner, ctx, repo or None)
    with _tokens_lock:
        _tokens[_token_key(app, iid, target, ctx)] = cred
    return cred


def _token_key(
    app: AppSpec, iid: int, target: str | None, ctx: Ctx
) -> tuple[str, int, int, str]:
    repo = (target or "").partition("/")[2].lower()
    return (ctx.identity, app.app_id, iid, repo)


async def _credential(app: AppSpec, target: str | None, ctx: Ctx) -> Credential:
    app_jwt = _sign(app, ctx)
    iid = await _installation_id(app, app_jwt, target, ctx)
    with _tokens_lock:
        cached = _fresh(_tokens.get(_token_key(app, iid, target, ctx)))
    if cached:
        return cached
    try:
        return await _mint(app, app_jwt, iid, target, ctx)
    except IdentityRefused as refusal:
        if refusal.code != NO_AGENT_IDENTITY or app.installation_id is not None:
            raise
    # A looked-up installation id may be stale (App reinstalled): look up again.
    _installations.pop((ctx.identity, app.app_id, (target or "").lower()), None)
    iid = await _installation_id(app, app_jwt, target, ctx)
    return await _mint(app, app_jwt, iid, target, ctx)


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
    # asyncio.Lock binds to the loop that contends on it, and the credential
    # server resolves on its own loop: one lock per (key, running loop).
    loop_id = id(asyncio.get_running_loop())
    key = (identity.name, app.app_id, scope.lower(), loop_id)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        return await _credential(app, target, ctx)
