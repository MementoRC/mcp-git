"""GitHub App HTTP calls: installation lookup and token mint (issue #362, PR 3).

Errors carry a status code or exception class only: never a response body, a
JWT or a token. Everything raised is an :class:`IdentityRefused`.
"""

import os
import re
from datetime import datetime
from typing import Any, NamedTuple

import aiohttp

from ..utils.redact import redact
from .credential import Credential
from .refusal import IDENTITY_UNAVAILABLE, NO_AGENT_IDENTITY, IdentityRefused

__all__ = ["Ctx", "api_base_url", "lookup_installation", "mint_token"]

API_URL_ENV = "MCP_GIT_GITHUB_API_URL"
DEFAULT_API_URL = "https://api.github.com"
_TIMEOUT_S = 15


def api_base_url() -> str:
    """GitHub API root (``MCP_GIT_GITHUB_API_URL`` overrides it, for tests and GHE)."""
    return os.environ.get(API_URL_ENV, DEFAULT_API_URL).rstrip("/")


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


RATE_LIMITED = 429


def _effective_status(resp: aiohttp.ClientResponse) -> int:
    """A 403 that is a rate limit is reported as 429, never as 'not installed'."""
    if resp.status == 403 and (
        resp.headers.get("X-RateLimit-Remaining") == "0"
        or "Retry-After" in resp.headers
    ):
        return RATE_LIMITED
    return resp.status


async def _read_json(resp: aiohttp.ClientResponse) -> Any:
    """The JSON body, or None when empty or not JSON (error bodies are best effort).

    The body is only inspected (e.g. for a "suspended" message), never logged.
    """
    try:
        return await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, ValueError):
        if resp.ok:
            raise
        return None


async def _call(
    method: str,
    path: str,
    app_jwt: str,
    ctx: Ctx,
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    url = api_base_url() + path
    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(method, url, headers=headers, json=body) as resp:
                data = await _read_json(resp)
                return _effective_status(resp), data
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        hint = f"GitHub API unreachable ({type(exc).__name__}). Retry later."
        raise ctx.refuse(IDENTITY_UNAVAILABLE, hint) from None


_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")


def valid_segment(value: str) -> bool:
    """A single GitHub path segment: no slashes, no dot segments."""
    return bool(_SEGMENT.fullmatch(value)) and value not in (".", "..")


def _lookup_paths(owner: str, repo: str | None) -> list[str]:
    if repo:
        return [f"/repos/{owner}/{repo}/installation"]
    return [f"/orgs/{owner}/installation", f"/users/{owner}/installation"]


async def lookup_installation(
    app_jwt: str, owner: str, repo: str | None, ctx: Ctx
) -> int:
    """Installation id of the App on *owner* (or on the repo), via the App JWT."""
    if not valid_segment(owner) or (repo is not None and not valid_segment(repo)):
        raise ctx.refuse(IDENTITY_UNAVAILABLE, "invalid owner or repository name")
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


def _is_suspended(data: object) -> bool:
    """GitHub answers a suspended installation with 403 "...has been suspended"."""
    message = data.get("message") if isinstance(data, dict) else None
    return isinstance(message, str) and "suspended" in message.lower()


async def mint_token(
    app_jwt: str,
    installation_id: int,
    owner: str,
    ctx: Ctx,
    repo: str | None = None,
    permissions: dict[str, str] | None = None,
) -> Credential:
    """Mint an installation access token; ``expires_at`` comes from the API.

    With *repo* the token is restricted to that one repository; with
    *permissions* it is narrowed to those permission levels.
    """
    path = f"/app/installations/{installation_id}/access_tokens"
    body: dict[str, Any] = {}
    if repo:
        body["repositories"] = [repo]
    if permissions is not None:
        if not permissions:
            raise ValueError("permissions must not be an empty map")
        body["permissions"] = permissions
    status, data = await _call("POST", path, app_jwt, ctx, body or None)
    if status == 404 or (status == 403 and _is_suspended(data)):
        raise ctx.not_installed(owner)
    token = data.get("token") if isinstance(data, dict) else None
    if status != 201 or not isinstance(token, str) or not token:
        raise ctx.status_error("token mint", status)
    expires = _parse_expiry(data.get("expires_at"), ctx)
    return Credential.for_token(token, ctx.identity, expires)
