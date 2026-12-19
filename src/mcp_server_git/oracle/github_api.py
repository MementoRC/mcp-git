"""Thin JSON helpers over the GitHub REST API, bound to one repo and one token (#398).

Every request goes through ``GitHubClient`` (so ``check_rest`` and
``refuse_rest_merge`` still apply). Methods return parsed JSON or raise
:class:`OracleApiError`; the error text carries a status or exception class,
never a response body or a token.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp

from ..github.client import GitHubClient, github_client_context

__all__ = ["OracleApi", "OracleApiError", "PullRequest", "open_api"]

_PAGE = 100
_MAX_PAGES = 30


class OracleApiError(Exception):
    """A GitHub call failed or answered something unusable."""


@dataclass(frozen=True)
class PullRequest:
    head_sha: str
    base_ref: str
    user: str


class OracleApi:
    """The calls the oracle poster needs, for ``owner/repo``."""

    def __init__(self, client: GitHubClient, owner: str, repo: str) -> None:
        self._client = client
        self.slug = f"{owner}/{repo}"
        self._root = f"repos/{quote(owner, safe='')}/{quote(repo, safe='')}"

    async def get_owner_type(self) -> str:
        data = await self._json("get", "", 200)
        owner = data.get("owner") if isinstance(data, dict) else None
        kind = owner.get("type") if isinstance(owner, dict) else None
        if not isinstance(kind, str):
            raise OracleApiError("repository: unexpected payload")
        return kind

    async def list_check_runs(self, head_sha: str) -> list[dict[str, Any]]:
        return await self._paged(f"commits/{head_sha}/check-runs", "check_runs")

    async def _json(self, method: str, path: str, ok: int, **kwargs: Any) -> Any:
        try:
            url = f"{self._root}/{path}" if path else self._root
            response = await getattr(self._client, method)(url, **kwargs)
            if response.status != ok:
                raise OracleApiError(f"{method.upper()} {path}: HTTP {response.status}")
            return await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise OracleApiError(
                f"{method.upper()} {path}: {type(exc).__name__}"
            ) from None

    async def get_pr(self, number: int) -> PullRequest:
        data = await self._json("get", f"pulls/{number}", 200)
        try:
            return PullRequest(
                head_sha=data["head"]["sha"],
                base_ref=data["base"]["ref"],
                user=data["user"]["login"],
            )
        except (KeyError, TypeError):
            raise OracleApiError(f"pulls/{number}: unexpected payload") from None

    async def _paged(self, path: str, key: str | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            query = {"per_page": _PAGE, "page": page}
            data = await self._json("get", path, 200, params=query)
            chunk = data.get(key) if key and isinstance(data, dict) else data
            if not isinstance(chunk, list):
                raise OracleApiError(f"{path}: unexpected payload")
            items.extend(chunk)
            if len(chunk) < _PAGE:
                return items
        raise OracleApiError(f"{path}: more than {_MAX_PAGES} pages")

    async def list_reviews(self, number: int) -> list[dict[str, Any]]:
        return await self._paged(f"pulls/{number}/reviews")

    async def get_branch_rules(self, base: str) -> list[dict[str, Any]]:
        return await self._paged(f"rules/branches/{quote(base, safe='/')}")

    async def get_ruleset(self, ruleset_id: int) -> dict[str, Any]:
        data = await self._json("get", f"rulesets/{ruleset_id}", 200)
        if not isinstance(data, dict):
            raise OracleApiError(f"rulesets/{ruleset_id}: unexpected payload")
        return data

    async def create_check_run(
        self,
        name: str,
        head_sha: str,
        *,
        title: str,
        summary: str,
        conclusion: str = "success",
    ) -> dict[str, Any]:
        body = {
            "name": name,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": title, "summary": summary},
        }
        return await self._json("post", "check-runs", 201, json=body)

    async def list_workflow_runs(
        self, workflow: str, head_sha: str
    ) -> list[dict[str, Any]]:
        path = f"actions/workflows/{quote(workflow, safe='')}/runs"
        data = await self._json(
            "get", path, 200, params={"head_sha": head_sha, "per_page": _PAGE}
        )
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        if not isinstance(runs, list):
            raise OracleApiError(f"{path}: unexpected payload")
        return runs

    async def rerun_workflow_run(self, run_id: int) -> None:
        await self._json("post", f"actions/runs/{run_id}/rerun", 201)


@asynccontextmanager
async def open_api(token: str, owner: str, repo: str) -> AsyncIterator[OracleApi]:
    """An :class:`OracleApi` for *token*; the HTTP session is always closed."""
    try:
        async with github_client_context(token) as client:
            yield OracleApi(client, owner, repo)
    except ValueError as exc:
        raise OracleApiError(str(exc)) from None
