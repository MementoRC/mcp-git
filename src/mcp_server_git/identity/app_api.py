"""GitHub App HTTP calls: installation lookup and token mint (issue #362, PR 3).

Errors carry a status code or exception class only: never a response body, a
JWT or a token. Everything raised is an :class:`IdentityRefused`.
"""

import os
from datetime import datetime
from typing import Any, NamedTuple

import aiohttp

from ..utils.redact import redact
from .credential import Credential
from .refusal import IDENTITY_UNAVAILABLE, NO_AGENT_IDENTITY, IdentityRefused

__all__ = ["Ctx", "lookup_installation", "mint_token"]

API_URL_ENV = "MCP_GIT_GITHUB_API_URL"
DEFAULT_API_URL = "https://api.github.com"
_TIMEOUT_S = 15


class Ctx(NamedTuple):
    """Who is asking, for error messages."""

    target: str | None
    identity: str

    def refuse(self, code: str, hint: str) -> IdentityRefused:
        return IdentityRefused(code, self.target, self.identity, redact(hint))

    def status_error(self, what: str, status: int) -> IdentityRefused:
        hint = f"GitHub App {what} failed (HTTP {status}). Check app_id and key."
        return self.refuse(IDENTITY_UNAVAILABLE, hint)

    def not_installed(self, owner: str) -> IdentityRefused:
        return self.refuse(NO_AGENT_IDENTITY, f"App not installed on {owner}")


async def _call(method: str, path: str, app_jwt: str, ctx: Ctx) -> tuple[int, Any]:
    url = os.environ.get(API_URL_ENV, DEFAULT_API_URL).rstrip("/") + path
    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(method, url, headers=headers) as resp:
                data = await resp.json(content_type=None) if resp.ok else None
                return resp.status, data
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        hint = f"GitHub API unreachable ({type(exc).__name__}). Retry later."
        raise ctx.refuse(IDENTITY_UNAVAILABLE, hint) from None


def _lookup_paths(owner: str, repo: str | None) -> list[str]:
    if repo:
        return [f"/repos/{owner}/{repo}/installation"]
    return [f"/orgs/{owner}/installation", f"/users/{owner}/installation"]


async def lookup_installation(
    app_jwt: str, owner: str, repo: str | None, ctx: Ctx
) -> int:
    """Installation id of the App on *owner* (or on the repo), via the App JWT."""
    for path in _lookup_paths(owner, repo):
        status, data = await _call("GET", path, app_jwt, ctx)
        if status == 404:
            continue
        if status != 200 or not isinstance(data, dict):
            raise ctx.status_error("installation lookup", status)
        if data.get("suspended_at") or not isinstance(data.get("id"), int):
            raise ctx.not_installed(owner)
        return data["id"]
    raise ctx.not_installed(owner)


def _parse_expiry(value: object, ctx: Ctx) -> datetime:
    try:
        expires = datetime.fromisoformat(str(value))
    except ValueError:
        raise ctx.status_error("token mint (bad expires_at)", 201) from None
    if expires.tzinfo is None:
        raise ctx.status_error("token mint (naive expires_at)", 201)
    return expires


async def mint_token(
    app_jwt: str, installation_id: int, owner: str, ctx: Ctx
) -> Credential:
    """Mint an installation access token; ``expires_at`` comes from the API."""
    path = f"/app/installations/{installation_id}/access_tokens"
    status, data = await _call("POST", path, app_jwt, ctx)
    if status in (403, 404):
        raise ctx.not_installed(owner)
    if status != 201 or not isinstance(data, dict) or not data.get("token"):
        raise ctx.status_error("token mint", status)
    expires = _parse_expiry(data.get("expires_at"), ctx)
    return Credential.for_token(data["token"], ctx.identity, expires)
