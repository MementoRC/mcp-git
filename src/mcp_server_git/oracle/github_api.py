"""Thin JSON helpers over the GitHub REST API, bound to one repo and one token (#398).

Every request goes through ``GitHubClient`` (so ``check_rest`` and
``refuse_rest_merge`` still apply). Methods return parsed JSON or raise
:class:`OracleApiError`; the error text carries a status or exception class,
never a response body or a token.
"""

import asyncio
import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp

from ..github.client import GitHubClient, github_client_context

__all__ = [
    "OracleApi",
    "OracleApiError",
    "OracleListTooLong",
    "PullRequest",
    "open_api",
]

_PAGE = 100
_MAX_PAGES = 30
_TIMEOUT_S = 30


class OracleApiError(Exception):
    """A GitHub call failed or answered something unusable."""


class OracleListTooLong(OracleApiError):
    """A paged listing reached the page cap, so it may be incomplete."""


@dataclass(frozen=True)
class PullRequest:
    head_sha: str
    base_ref: str
    user: str
    base_sha: str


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

    async def _json(
        self,
        method: str,
        path: str,
        ok: int,
        *,
        body: bool = True,
        missing_ok: bool = False,
        **kwargs: Any,
    ) -> Any:
        try:
            url = f"{self._root}/{path}" if path else self._root
            async with asyncio.timeout(_TIMEOUT_S):
                response = await getattr(self._client, method)(url, **kwargs)
                if missing_ok and response.status == 404:
                    return None
                if response.status != ok:
                    raise OracleApiError(
                        f"{method.upper()} {path}: HTTP {response.status}"
                    )
                return await response.json(content_type=None) if body else None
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
                base_sha=data["base"]["sha"],
            )
        except (KeyError, TypeError):
            raise OracleApiError(f"pulls/{number}: unexpected payload") from None

    async def list_open_prs(self) -> list[int]:
        prs = await self._paged("pulls", extra={"state": "open"})
        try:
            return [int(pr["number"]) for pr in prs]
        except (KeyError, TypeError, ValueError):
            raise OracleApiError("pulls: unexpected payload") from None

    async def list_pr_files(self, number: int) -> list[str]:
        """Paths the PR changes (both sides of a rename), merge-base to head.

        ``pulls/N/files`` diffs the head against the merge base with the base
        branch, so it is the set of files a merge could alter. Paged to the API
        limit of 3000 files; more raises :class:`OracleListTooLong`, which the
        applicability decision turns into "protected" (the full gate).
        """
        files = await self._paged(f"pulls/{number}/files")
        try:
            paths = [f["filename"] for f in files]
            paths += [f["previous_filename"] for f in files if "previous_filename" in f]
        except (KeyError, TypeError):
            raise OracleApiError(f"pulls/{number}/files: unexpected payload") from None
        return paths

    async def get_file(self, path: str, ref: str) -> str | None:
        """UTF-8 text of *path* at commit *ref*; None when the file is absent."""
        data = await self._json(
            "get",
            f"contents/{quote(path, safe='/')}",
            200,
            params={"ref": ref},
            missing_ok=True,
        )
        if data is None:
            return None
        try:
            if data["type"] != "file" or data["encoding"] != "base64":
                raise ValueError(path)
            return base64.b64decode(data["content"]).decode("utf-8")
        except (KeyError, TypeError, ValueError):
            raise OracleApiError(f"contents/{path}: unexpected payload") from None

    async def get_first_parent(self, sha: str) -> str:
        data = await self._json("get", f"commits/{quote(sha, safe='')}", 200)
        try:
            return str(data["parents"][0]["sha"])
        except (KeyError, IndexError, TypeError):
            raise OracleApiError(f"commits/{sha}: no first parent") from None

    async def compare(self, base: str, head: str) -> tuple[str, list[str]]:
        """Compare status and changed paths (both rename sides) of base...head.

        Reads at most 4 pages of 100 files (enough to tell the caller the diff
        reached its 300-file cap, past which it must not trust the list).
        """
        path = f"compare/{quote(base, safe='')}...{quote(head, safe='')}"
        paths: list[str] = []
        status = ""
        try:
            for page in range(1, 5):
                query = {"per_page": _PAGE, "page": page}
                data = await self._json("get", path, 200, params=query)
                status, files = str(data["status"]), data["files"]
                paths += [f["filename"] for f in files]
                paths += [
                    f["previous_filename"] for f in files if "previous_filename" in f
                ]
                if len(files) < _PAGE:
                    break
        except (KeyError, TypeError):
            raise OracleApiError("compare: unexpected payload") from None
        return status, paths

    async def list_queue_refs(self) -> list[dict[str, Any]]:
        """Merge-queue branches: ``refs/heads/gh-readonly-queue/...`` entries."""
        return await self._paged("git/matching-refs/heads/gh-readonly-queue/")

    async def _paged(
        self,
        path: str,
        key: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            query = {**(extra or {}), "per_page": _PAGE, "page": page}
            data = await self._json("get", path, 200, params=query)
            chunk = data.get(key) if key and isinstance(data, dict) else data
            if not isinstance(chunk, list):
                raise OracleApiError(f"{path}: unexpected payload")
            items.extend(chunk)
            if len(chunk) < _PAGE:
                return items
        raise OracleListTooLong(f"{path}: more than {_MAX_PAGES} pages")

    async def list_reviews(self, number: int) -> list[dict[str, Any]]:
        return await self._paged(f"pulls/{number}/reviews")

    async def get_branch_rules(self, base: str) -> list[dict[str, Any]]:
        return await self._paged(f"rules/branches/{quote(base, safe='')}")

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
        return await self._paged(path, "workflow_runs", {"head_sha": head_sha})

    async def rerun_workflow_run(self, run_id: int) -> None:
        await self._json("post", f"actions/runs/{run_id}/rerun", 201, body=False)


@asynccontextmanager
async def open_api(token: str, owner: str, repo: str) -> AsyncIterator[OracleApi]:
    """An :class:`OracleApi` for *token*; the HTTP session is always closed."""
    try:
        async with github_client_context(token) as client:
            yield OracleApi(client, owner, repo)
    except ValueError as exc:
        raise OracleApiError(str(exc)) from None
