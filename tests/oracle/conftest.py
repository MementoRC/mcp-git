"""A recorded-API style fake GitHub over a real local HTTP server (#398)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from mcp_server_git.oracle.config import OracleConfig, OracleRepo
from mcp_server_git.oracle.github_api import open_api

TOKEN = "ghs_" + "a" * 36
HEAD = "a" * 40
BASE = "b" * 40
SLUG = "acme/widgets"
GUARD = "oracle-guard.yml"


def review(
    state: str,
    commit: str = HEAD,
    *,
    id: int = 1,
    at: str = "2026-01-01T00:00:00Z",
    login: str = "acme",
) -> dict[str, Any]:
    return {
        "id": id,
        "user": {"login": login},
        "state": state,
        "commit_id": commit,
        "submitted_at": at,
    }


def guard_run(run_id: int, created: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": run_id,
        "status": "completed",
        "created_at": created,
        "event": "pull_request_target",
        "head_sha": HEAD,
        "pull_requests": [{"number": 5}],
        **extra,
    }


class FakeGitHub:
    """Serves canned payloads and records every mutating request."""

    def __init__(self) -> None:
        self.heads = [HEAD]
        self.reviews: list[dict[str, Any]] = [review("APPROVED")]
        self.rules: list[dict[str, Any]] = [{"type": "pull_request", "ruleset_id": 7}]
        self.rulesets: dict[int, dict[str, Any]] = {7: {"enforcement": "active"}}
        self.runs: list[dict[str, Any]] = [
            guard_run(11, "2026-01-01T00:00:00Z"),
            guard_run(12, "2026-01-02T00:00:00Z"),
        ]
        self.bases = ["main"]
        self.owner_type = "User"
        self.check_runs: list[dict[str, Any]] = []
        self.remember_posts = False
        self.pr_status = 200
        self.mint_status = 201
        self.pr_reads = 0
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.mint_bodies: list[dict[str, Any]] = []

    async def pull(self, request: web.Request) -> web.Response:
        if self.pr_status != 200:
            return web.json_response({"token": TOKEN}, status=self.pr_status)
        pick = min(self.pr_reads, len(self.heads) - 1)
        base = self.bases[min(self.pr_reads, len(self.bases) - 1)]
        self.pr_reads += 1
        return web.json_response(
            {
                "head": {"sha": self.heads[pick]},
                "base": {"ref": base, "sha": BASE},
                "user": {"login": "bot"},
            }
        )

    async def repository(self, request: web.Request) -> web.Response:
        return web.json_response({"owner": {"type": self.owner_type}})

    async def commit_check_runs(self, request: web.Request) -> web.Response:
        return web.json_response({"check_runs": self.check_runs})

    async def reviews_page(self, request: web.Request) -> web.Response:
        q = request.query
        size, page = int(q.get("per_page", 30)), int(q.get("page", 1))
        return web.json_response(self.reviews[(page - 1) * size : page * size])

    async def branch_rules(self, request: web.Request) -> web.Response:
        return web.json_response(self.rules)

    async def ruleset(self, request: web.Request) -> web.Response:
        found = self.rulesets.get(int(request.match_info["i"]))
        if found is None:
            return web.json_response({}, status=404)
        return web.json_response(found)

    async def check_run(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.posts.append(("check-run", body))
        if self.remember_posts:
            done = {
                "status": "completed",
                "conclusion": "success",
                "app": {"id": 6065931},
            }
            self.check_runs.append({"name": body["name"], **done})
        return web.json_response({"id": 1}, status=201)

    async def workflow_runs(self, request: web.Request) -> web.Response:
        q = request.query
        size, page = int(q.get("per_page", 30)), int(q.get("page", 1))
        window = self.runs[(page - 1) * size : page * size]
        return web.json_response({"workflow_runs": window})

    async def rerun(self, request: web.Request) -> web.Response:
        self.posts.append(("rerun", {"run_id": int(request.match_info["i"])}))
        return web.Response(status=201)  # real GitHub answers with no body

    async def mint(self, request: web.Request) -> web.Response:
        self.mint_bodies.append(await request.json())
        if self.mint_status != 201:
            return web.json_response({"message": TOKEN}, status=self.mint_status)
        expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        return web.json_response({"token": TOKEN, "expires_at": expires}, status=201)

    def app(self) -> web.Application:
        app = web.Application()
        repo = "/repos/{o}/{r}"
        app.router.add_get(repo, self.repository)
        app.router.add_get(repo + "/commits/{s}/check-runs", self.commit_check_runs)
        app.router.add_get(repo + "/pulls/{n}", self.pull)
        app.router.add_get(repo + "/pulls/{n}/reviews", self.reviews_page)
        app.router.add_get(repo + "/rules/branches/{b:.+}", self.branch_rules)
        app.router.add_get(repo + "/rulesets/{i}", self.ruleset)
        app.router.add_post(repo + "/check-runs", self.check_run)
        app.router.add_get(repo + "/actions/workflows/{w}/runs", self.workflow_runs)
        app.router.add_post(repo + "/actions/runs/{i}/rerun", self.rerun)
        app.router.add_post("/app/installations/{i}/access_tokens", self.mint)
        return app


@pytest.fixture
async def fake(monkeypatch):
    github = FakeGitHub()
    server = TestServer(github.app())
    await server.start_server()
    monkeypatch.setenv("MCP_GIT_GITHUB_API_URL", str(server.make_url("")))
    yield github
    await server.close()


@pytest.fixture
async def api(fake):
    async with open_api(TOKEN, "acme", "widgets") as opened:
        yield opened


@pytest.fixture
async def fake2(monkeypatch):
    from .fake_phase2 import serving  # lazy: fake_phase2 imports this module

    async with serving(monkeypatch) as github:
        yield github


@pytest.fixture
async def api2(fake2):
    async with open_api(TOKEN, "acme", "widgets") as opened:
        yield opened


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "oracle.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    return path


@pytest.fixture
def oracle_config(key_file: Path) -> OracleConfig:
    return OracleConfig(
        app_id=6065931,
        private_key_file=key_file,
        repos=(OracleRepo(SLUG, GUARD),),
        installation_id=99,
    )
