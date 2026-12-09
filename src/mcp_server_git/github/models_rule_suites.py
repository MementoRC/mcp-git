"""Input models for the read-only rule-suites tools."""

from typing import Literal

from pydantic import BaseModel, Field


class GitHubListRuleSuites(BaseModel):
    """Read-only: list ruleset evaluations (rule suites) for a repository."""

    repo_owner: str
    repo_name: str
    ref: str | None = Field(
        default=None, description="Only evaluations of this ref (e.g. refs/heads/main)"
    )
    time_period: Literal["hour", "day", "week", "month"] | None = None
    actor_name: str | None = Field(
        default=None, description="Only evaluations of pushes by this actor"
    )
    rule_suite_result: Literal["pass", "fail", "bypass", "all"] | None = Field(
        default=None, description="Filter by result; 'bypass' finds bypassed rules"
    )
    after_sha: str | None = Field(
        default=None,
        description="Client-side filter: keep suites whose after_sha starts with this",
    )
    head_sha: str | None = Field(
        default=None,
        description="Alias of after_sha (the pushed head, e.g. a PR head or merge commit)",
    )
    per_page: int = Field(default=30, ge=1, le=100)
    page: int = Field(default=1, ge=1)


class GitHubGetRuleSuite(BaseModel):
    """Read-only: one rule suite with each rule's source, enforcement and result."""

    repo_owner: str
    repo_name: str
    rule_suite_id: int
