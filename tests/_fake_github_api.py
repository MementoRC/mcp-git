"""A local aiohttp stand-in for the GitHub REST API (issue #362).

``GET /user`` answers with the login registered for the bearer token (401 for an
unknown token); ``POST .../access_tokens`` mints a ``ghs_`` token; every other
request is recorded and answered ``200 {}``.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

VALID_PAT = "ghp_" + "a" * 36
OTHER_PAT = "ghp_" + "b" * 36


class FakeApi:
    def __init__(self) -> None:
        self.logins: dict[str, str] = {}
        self.requests: list[tuple[str, str]] = []
        self.reject_repo_calls = False  # answer 401 to /repos/... (dead App token)
        # Canned ``path -> (status, JSON body)`` answers; the last query string
        # seen per path is kept in ``queries``.
        self.responses: dict[str, tuple[int, Any]] = {}
        self.queries: dict[str, dict[str, str]] = {}
        self.mints = 0
        # When set, ``POST .../access_tokens`` answers (status, JSON body, headers).
        self.mint_error: tuple[int, dict, dict[str, str]] | None = None

    def count(self, path: str) -> int:
        return sum(1 for _method, p in self.requests if p == path)

    def _mint(self) -> web.Response:
        self.mints += 1
        expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        token = f"ghs_{self.mints:02d}" + "x" * 34
        return web.json_response(
            {"token": token, "expires_at": expires.replace("+00:00", "Z")}, status=201
        )

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append((request.method, request.path))
        if request.path.endswith("/access_tokens"):
            if self.mint_error is not None:
                status, body, headers = self.mint_error
                return web.json_response(body, status=status, headers=headers)
            return self._mint()
        self.queries[request.path] = dict(request.query)
        if request.path in self.responses:
            status, body = self.responses[request.path]
            return web.json_response(body, status=status)
        if self.reject_repo_calls and request.path.startswith("/repos/"):
            return web.json_response({"message": "Bad credentials"}, status=401)
        if request.path == "/user":
            bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
            login = self.logins.get(bearer)
            if login is None:
                return web.json_response({}, status=401)
            return web.json_response({"login": login})
        return web.json_response({})


@asynccontextmanager
async def serve_fake_api(monkeypatch) -> AsyncIterator[FakeApi]:
    """Run the fake API and point ``MCP_GIT_GITHUB_API_URL`` at it."""
    fake = FakeApi()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("MCP_GIT_GITHUB_API_URL", str(server.make_url("")))
    try:
        yield fake
    finally:
        await server.close()
