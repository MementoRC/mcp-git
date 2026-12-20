"""The API surface and result type of the oracle poster (#398)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .github_api import PullRequest

__all__ = ["OracleApiPort", "PostResult"]


class OracleApiPort(Protocol):
    slug: str

    async def get_owner_type(self) -> str: ...
    async def get_pr(self, number: int) -> PullRequest: ...
    async def list_reviews(self, number: int) -> Sequence[dict[str, Any]]: ...
    async def get_branch_rules(self, base: str) -> Sequence[dict[str, Any]]: ...
    async def get_ruleset(self, ruleset_id: int) -> dict[str, Any]: ...
    async def list_check_runs(self, head_sha: str) -> Sequence[dict[str, Any]]: ...
    async def create_check_run(
        self,
        name: str,
        head_sha: str,
        *,
        title: str,
        summary: str,
        conclusion: str = "success",
    ) -> dict[str, Any]: ...
    async def list_workflow_runs(
        self, workflow: str, head_sha: str
    ) -> Sequence[dict[str, Any]]: ...
    async def rerun_workflow_run(self, run_id: int) -> None: ...
    async def list_open_prs(self) -> Sequence[int]: ...
    async def list_pr_files(self, number: int) -> Sequence[str]: ...
    async def get_file(self, path: str, ref: str) -> str | None: ...
    async def list_queue_refs(self) -> Sequence[dict[str, Any]]: ...
    async def get_first_parent(self, sha: str) -> str: ...
    async def compare(self, base: str, head: str) -> tuple[str, Sequence[str]]: ...


@dataclass(frozen=True)
class PostResult:
    """Outcome: ``refusal`` set means a gate (or a POST) failed.

    ``posted`` are the checks written by this call, ``skipped`` those that
    already had a successful run from this App on the head. ``error`` marks a
    refusal that is a failure (GitHub call or POST failed, misconfiguration)
    rather than a normal "not ready yet".
    """

    head_sha: str | None = None
    posted: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    rerun_run_id: int | None = None
    refusal: str | None = None
    rerun_error: str | None = None
    rerun_note: str | None = None
    error: bool = False

    @property
    def ok(self) -> bool:
        return self.refusal is None and self.rerun_error is None
