"""GitHub API client and authentication"""

import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import aiohttp

from ..identity import current_target
from ..identity.app_api import api_base_url
from ..identity.app_tokens import evict_token
from ..identity.broker import LEGACY_IDENTITY, resolve
from ..identity.credential import fingerprint_of
from ..identity.merge_gate import refuse_graphql_merge, refuse_rest_merge
from ..identity.owner_ops import check_graphql, check_rest
from ..identity.refusal import IDENTITY_UNAVAILABLE, IdentityRefused
from .graphql_errors import summarize_graphql_errors

logger = logging.getLogger(__name__)


class GraphQLError(Exception):
    """Raised when a GitHub GraphQL response contains a top-level ``errors``
    array.

    GraphQL returns HTTP 200 even when the operation failed — the failure
    lives in ``errors``, not the status code. Raising here (rather than
    silently returning the errors alongside ``data``) makes it hard for a
    caller to accidentally treat a failed mutation as a success.
    """

    def __init__(self, errors: list[dict[str, Any]]):
        self.errors = errors
        messages = summarize_graphql_errors(errors)
        super().__init__(f"GraphQL request failed: {messages}")


@dataclass
class GitHubClient:
    """GitHub API client with authentication and rate limiting."""

    token: str
    session: aiohttp.ClientSession
    base_url: str = "https://api.github.com"

    def __post_init__(self):
        """Validate GitHub token format"""
        if not self._is_valid_github_token(self.token):
            logger.warning("⚠️ GitHub token format appears invalid")

    @staticmethod
    def _is_valid_github_token(token: str) -> bool:
        """Validate GitHub token format"""
        if not token or len(token.strip()) == 0:
            return False

        # GitHub token patterns
        patterns = [
            r"^ghp_[a-zA-Z0-9]{36}$",  # Personal access tokens (classic)
            r"^github_pat_[a-zA-Z0-9_]{82}$",  # Fine-grained personal access tokens
            r"^ghs_[a-zA-Z0-9_]{36,255}$",  # GitHub App installation tokens
            r"^ghu_[a-zA-Z0-9]{36}$",  # GitHub App user tokens
        ]

        return any(re.match(pattern, token.strip()) for pattern in patterns)

    async def get(
        self,
        endpoint: str,
        *,
        accept: str = "application/vnd.github.v3+json",
        api_version: str | None = None,
        **kwargs,
    ) -> aiohttp.ClientResponse:
        """Make GET request to GitHub API.

        ``api_version`` sets X-GitHub-Api-Version for this request only.
        """
        headers = {"Accept": accept}
        if api_version:
            headers["X-GitHub-Api-Version"] = api_version
        return await self._request("GET", endpoint, headers, **kwargs)

    async def _request(
        self, method: str, endpoint: str, headers: dict[str, str], **kwargs
    ) -> aiohttp.ClientResponse:
        """Send one request: owner-only and gated-merge backstops first, App-token 401 eviction after."""
        check_rest(method, endpoint)
        await refuse_rest_merge(method, endpoint, self.token)
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        full = {
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "MCP-Git-Server/1.1.0",
            **headers,
        }
        send = getattr(self.session, method.lower())
        response = await send(url, headers=full, **kwargs)
        self._note_status(response.status)
        return response

    def _note_status(self, status: int) -> None:
        """A 401 means the token is dead: drop it from the App token cache."""
        if status == 401 and evict_token(fingerprint_of(self.token)):
            logger.warning("GitHub rejected an App token (401); evicted for re-mint")

    async def _rest(
        self, method: str, endpoint: str, **kwargs
    ) -> aiohttp.ClientResponse:
        return await self._request(
            method, endpoint, {"Accept": "application/vnd.github.v3+json"}, **kwargs
        )

    async def post(self, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Make POST request to GitHub API"""
        return await self._rest("POST", endpoint, **kwargs)

    async def patch(self, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Make PATCH request to GitHub API"""
        return await self._rest("PATCH", endpoint, **kwargs)

    async def put(self, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Make PUT request to GitHub API"""
        return await self._rest("PUT", endpoint, **kwargs)

    async def delete(self, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Make DELETE request to GitHub API"""
        return await self._rest("DELETE", endpoint, **kwargs)

    async def graphql(
        self, query: str, variables: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Execute a GraphQL request against ``/graphql``.

        GitHub's GraphQL endpoint returns HTTP 200 even when the operation
        fails; errors are reported in a top-level ``errors`` array in the
        JSON body instead. This method raises :class:`GraphQLError` when
        that array is non-empty, so a caller cannot mistake a failed
        mutation for success by checking only the HTTP status.

        Returns the ``data`` object of a successful response.
        """
        check_graphql(query)
        await refuse_graphql_merge(query, self.token)
        payload: dict[str, Any] = {"query": query}
        if variables is not None:
            payload["variables"] = variables

        response = await self._rest("POST", "graphql", json=payload)
        if response.status != 200:
            error_text = await response.text()
            raise GraphQLError([{"message": f"HTTP {response.status}: {error_text}"}])

        result = await response.json()
        errors = result.get("errors")
        if errors:
            raise GraphQLError(errors)

        return result.get("data", {})


def _client_for(token: str) -> GitHubClient | None:
    """Client for *token*, or None when its format is invalid."""
    if not GitHubClient._is_valid_github_token(token):
        logger.warning("⚠️ GitHub token appears to be invalid format")
        return None
    # Create aiohttp session (caller is responsible for closing)
    return GitHubClient(
        token=token, session=aiohttp.ClientSession(), base_url=api_base_url()
    )


@asynccontextmanager
async def github_client_context(token: str | None = None):
    """Async context manager for GitHub client with guaranteed resource cleanup.

    The token comes from ``identity.broker.resolve`` for the current call's
    target; a refusal propagates as :class:`IdentityRefused`. An explicit
    *token* (the oracle poster's narrowed App token) skips the broker.
    """
    client = None
    try:
        if token is not None:
            client = _client_for(token)
            if not client:
                raise ValueError("Token has an unsupported format.")
            yield client
            return
        credential = await resolve(current_target.get())
        client = _client_for(credential.token)
        if not client and credential.identity != LEGACY_IDENTITY:
            raise IdentityRefused(
                IDENTITY_UNAVAILABLE,
                current_target.get(),
                credential.identity,
                "Token has an unsupported format. Fix the identity env file.",
            )
        if not client:
            raise ValueError(
                "GitHub token not configured. Set GITHUB_TOKEN environment variable."
            )
        yield client
    finally:
        if client and client.session:
            try:
                await client.session.close()
            except Exception as cleanup_error:
                logger.warning(f"Error during client cleanup: {cleanup_error}")
