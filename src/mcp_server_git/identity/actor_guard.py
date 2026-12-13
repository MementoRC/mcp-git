"""Actor guard: a resolved credential must not act as an owner login (#362, PR 2).

Invariant 8: owner tokens are never used. Before a credential is first used,
``GET /user`` names the login it acts as; a login in ``[policy] owner_logins``
is refused (``OWNER_CREDENTIAL_REJECTED``) in strict mode and only logged when
strict is off.

* Logins are cached by :attr:`Credential.fingerprint` (never the token), so a
  swapped token is re-verified. The owner comparison runs on every call against
  the *current* ``owner_logins``, so a reload of ``identities.toml`` takes
  effect immediately without refetching.
* App installation tokens (``expires_at`` set) are never owners and cannot call
  ``/user``; they are skipped. The App itself is not verified via ``GET /app``:
  an installation token acts as the App's bot, whatever account owns the App.
* Without ``owner_logins`` there is nothing to compare, and no request is made.
"""

import asyncio
import logging

import aiohttp

from .app_api import api_base_url
from .credential import Credential
from .policy import current_policy
from .refusal import (
    IDENTITY_UNAVAILABLE,
    OWNER_CREDENTIAL_REJECTED,
    IdentityRefused,
)

logger = logging.getLogger(__name__)

__all__ = ["reset_actor_guard", "verify"]

_TIMEOUT_S = 15
_logins: dict[str, str] = {}  # fingerprint -> lower-cased login
_warned: set[str] = set()
_flights: dict[tuple[str, int], asyncio.Lock] = {}


def reset_actor_guard() -> None:
    """Forget cached logins and warnings (tests, or an explicit reload)."""
    _logins.clear()
    _flights.clear()
    _warned.clear()


def _unverifiable(cred: Credential, target: str | None, why: str) -> IdentityRefused:
    hint = f"cannot verify which account identity {cred.identity} acts as ({why})"
    return IdentityRefused(IDENTITY_UNAVAILABLE, target, cred.identity, hint)


async def _fetch_login(cred: Credential, target: str | None) -> str:
    headers = {
        "Authorization": f"Bearer {cred.token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "MCP-Git-Server/1.1.0",
    }
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{api_base_url()}/user", headers=headers) as resp:
                status = resp.status
                data = await resp.json(content_type=None) if resp.ok else None
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        raise _unverifiable(cred, target, type(exc).__name__) from None
    login = data.get("login") if isinstance(data, dict) else None
    if status != 200 or not isinstance(login, str) or not login:
        raise _unverifiable(cred, target, f"GET /user returned HTTP {status}")
    return login.lower()


async def _login_of(cred: Credential, target: str | None) -> str | None:
    """The cached or freshly fetched login; None when unverifiable and non-strict."""
    cached = _logins.get(cred.fingerprint)
    if cached is not None:
        return cached
    # Single flight per fingerprint: concurrent first uses share one GET /user.
    # asyncio.Lock binds to the loop that contends on it; the credential server
    # resolves on its own loop, so the lock is per (fingerprint, running loop).
    flight = (cred.fingerprint, id(asyncio.get_running_loop()))
    async with _flights.setdefault(flight, asyncio.Lock()):
        cached = _logins.get(cred.fingerprint)
        if cached is not None:
            return cached
        try:
            login = await _fetch_login(cred, target)
        except IdentityRefused as refusal:
            if current_policy().strict:
                raise
            logger.warning("actor_guard: %s", refusal)
            return None
        _logins[cred.fingerprint] = login
        return login


async def verify(cred: Credential, target: str | None) -> None:
    """Refuse (strict) or warn (non-strict) when *cred* acts as an owner login.

    Raises:
        IdentityRefused: ``OWNER_CREDENTIAL_REJECTED`` for an owner login, or
            ``IDENTITY_UNAVAILABLE`` when strict and the login is unverifiable.
    """
    policy = current_policy()
    if not policy.owner_logins:
        return
    if cred.expires_at is not None:
        # App installation token: minted from an owner-configured App, so the
        # actor is the App's bot, never the owner's account. GET /app is not
        # called and no slug check is done, on purpose.
        return
    login = await _login_of(cred, target)
    policy = current_policy()  # re-read: identities.toml may reload during the await
    if login is None or login not in policy.owner_logins:
        return
    refusal = IdentityRefused(
        OWNER_CREDENTIAL_REJECTED,
        target,
        cred.identity,
        f"identity {cred.identity} acts as an owner login; map the target to an "
        "agent (bot or App) identity instead",
    )
    if policy.strict:
        raise refusal
    if cred.fingerprint not in _warned:
        _warned.add(cred.fingerprint)
        logger.warning("actor_guard (non-strict, allowed): %s", refusal)
