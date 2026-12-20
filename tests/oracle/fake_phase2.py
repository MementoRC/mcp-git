"""FakeGitHub extended with the phase-2 read endpoints (#398)."""

import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from mcp_server_git.oracle.config import OracleConfig, OracleRepo, ProtectedSource

from .conftest import BASE, GUARD, SLUG, FakeGitHub

ACCEPTANCE_PATH = ".acceptance.yml"
GUARD_PATH = f".github/workflows/{GUARD}"
GROUP = "c" * 40

PARENT = "f" * 40


def acceptance(
    protected: str = "tests/acceptance/**",
    spec: str = "specs/*.feature",
    glue: str = "glue/test_*.py",
    derivations: str = "derivs",
    branch: str = "main",
) -> str:
    """An .acceptance.yml in roth_planner's shape with the guarded values set."""
    return f"""\
schema: 1
owner: acme
integration_branch: {branch}
spec:
  format: gherkin
  paths:
    - {spec}
glue:
  paths:
    - {glue}
derivations:
  dir: {derivations}
protected:
  paths:
    - {protected}
red_at_base:
  overlay:
    - tests/acceptance
"""


# Shape of roth_planner's .acceptance.yml (comments, quotes, extra entries).
ACCEPTANCE_YML = """\
schema: 1
owner: acme
integration_branch: main
spec:
  format: gherkin
  paths:
    - tests/acceptance/features/*.feature
glue:
  paths:
    - tests/acceptance/test_*.py
derivations:
  dir: tests/acceptance/derivations
protected:
  paths:
    - tests/acceptance/**
    - tests/acceptance.sha256
    # The gate itself
    - scripts/acceptance_gate/**
    - ".github/workflows/acceptance-gate.yml"
red_at_base:
  overlay:
    - tests/acceptance
"""

# Shape of hb-market-connector's oracle-guard caller workflow.
GUARD_YML = """\
name: Oracle Guard
on:
  pull_request_target:
    types: [opened, synchronize, reopened, edited]
jobs:
  oracle-guard:
    uses: Claire-s-Monster/ci-framework/.github/workflows/reusable-oracle-guard.yml@6668b4c
    with:
      oracle-path: tests/acceptance/oracle/
      manifest-path: tests/acceptance/oracle/MANIFEST.sha256
      required-check-names: oracle-audit,cross-model-review  # posted by the App
      approver-app-id: '6065931'
"""

ACCEPTANCE_SOURCE = ProtectedSource("acceptance_yml", ACCEPTANCE_PATH)
GUARD_SOURCE = ProtectedSource(
    "guard_workflow_input", GUARD_PATH, ("oracle-path", "manifest-path")
)


class Fake2(FakeGitHub):
    """Adds contents, PR list/files and merge-queue refs; records contents refs."""

    def __init__(self) -> None:
        super().__init__()
        self.files: dict[tuple[str, str], str] = {}
        self.changed: list[dict[str, Any]] = [{"filename": "README.md"}]
        self.open_prs = [5]
        self.queue_refs: list[dict[str, Any]] = []
        self.failing_repos: set[str] = set()
        self.content_refs: list[str] = []
        self.group_files: list[dict[str, Any]] = [{"filename": "README.md"}]
        self.compare_status = "ahead"
        self.compares: list[str] = []

    async def commit(self, request: web.Request) -> web.Response:
        return web.json_response({"parents": [{"sha": PARENT}, {"sha": GROUP}]})

    async def compare(self, request: web.Request) -> web.Response:
        self.compares.append(request.match_info["spec"])
        window = self._window(request, self.group_files)
        return web.json_response({"status": self.compare_status, "files": window})

    @staticmethod
    def _window(request: web.Request, items: list[Any]) -> list[Any]:
        size = int(request.query.get("per_page", 30))
        page = int(request.query.get("page", 1))
        return items[(page - 1) * size : page * size]

    def _paged(self, request: web.Request, items: list[Any]) -> web.Response:
        return web.json_response(self._window(request, items))

    async def pulls(self, request: web.Request) -> web.Response:
        if request.match_info["r"] in self.failing_repos:
            return web.json_response({}, status=500)
        return self._paged(request, [{"number": n} for n in self.open_prs])

    async def pull_files(self, request: web.Request) -> web.Response:
        return self._paged(request, self.changed)

    async def contents(self, request: web.Request) -> web.Response:
        ref = request.query["ref"]
        self.content_refs.append(ref)
        text = self.files.get((ref, request.match_info["p"]))
        if text is None:
            return web.json_response({}, status=404)
        body = {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(text.encode()).decode(),
        }
        return web.json_response(body)

    async def matching_refs(self, request: web.Request) -> web.Response:
        return self._paged(request, self.queue_refs)

    def app(self) -> web.Application:
        app = super().app()
        repo = "/repos/{o}/{r}"
        app.router.add_get(repo + "/pulls", self.pulls)
        app.router.add_get(repo + "/pulls/{n}/files", self.pull_files)
        app.router.add_get(repo + "/contents/{p:.+}", self.contents)
        app.router.add_get(repo + "/commits/{s}", self.commit)
        app.router.add_get(repo + "/compare/{spec:.+}", self.compare)
        app.router.add_get(
            repo + "/git/matching-refs/heads/gh-readonly-queue/", self.matching_refs
        )
        return app

    def queue_ref(self, number: int, head: str, group: str, base: str = "main") -> None:
        self.queue_refs.append(
            {
                "ref": f"refs/heads/gh-readonly-queue/{base}/pr-{number}-{head}",
                "object": {"sha": group},
            }
        )

    @property
    def check_posts(self) -> list[dict[str, Any]]:
        return [body for kind, body in self.posts if kind == "check-run"]


@asynccontextmanager
async def serving(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fake2]:
    """A running :class:`Fake2` with both trusted config files at BASE."""
    github = Fake2()
    github.files[(BASE, ACCEPTANCE_PATH)] = ACCEPTANCE_YML
    github.files[(BASE, GUARD_PATH)] = GUARD_YML
    server = TestServer(github.app())
    await server.start_server()
    monkeypatch.setenv("MCP_GIT_GITHUB_API_URL", str(server.make_url("")))
    try:
        yield github
    finally:
        await server.close()


def config_for(base: OracleConfig, source: ProtectedSource | None) -> OracleConfig:
    """*base* with the test repo's protected_source set to *source*."""
    repo = OracleRepo(SLUG, GUARD, protected_source=source)
    return OracleConfig(
        base.app_id, base.private_key_file, (repo,), base.installation_id
    )
