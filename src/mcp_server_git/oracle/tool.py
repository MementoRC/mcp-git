"""MCP tool ``github_post_oracle_checks`` (#398).

Takes only a repo and a PR number: no check name, SHA, method or path comes
from the caller. The check names are fixed by the gates module.
"""

from pydantic import BaseModel, Field

from ..github._tool import github_tool
from ..utils.tool_failure import fail
from .config import load_config
from .github_api import open_api
from .poster import PostResult, post_oracle_checks
from .token import mint_oracle_token

__all__ = ["GitHubPostOracleChecks", "github_post_oracle_checks"]


class GitHubPostOracleChecks(BaseModel):
    repo_owner: str = Field(description="Repository owner/organization")
    repo_name: str = Field(description="Repository name")
    pr_number: int = Field(description="Pull request number")


def _render(slug: str, pr_number: int, result: PostResult) -> str:
    if result.refusal:
        posted = (
            f" (already posted: {', '.join(result.posted)})" if result.posted else ""
        )
        return fail(
            f"❌ Oracle checks refused for {slug}#{pr_number}: {result.refusal}{posted}"
        )
    done = ", ".join(result.posted) or "nothing new"
    kept = f" (already present: {', '.join(result.skipped)})" if result.skipped else ""
    head = f"Posted {done}{kept} on {result.head_sha} for {slug}#{pr_number}."
    if result.rerun_error:
        return fail(f"⚠️ {head} Guard rerun failed: {result.rerun_error}")
    return f"✅ {head} Re-ran guard run {result.rerun_run_id}."


@github_tool("posting oracle checks")
async def github_post_oracle_checks(
    repo_owner: str, repo_name: str, pr_number: int
) -> str:
    """Gate, then post the oracle check runs on the PR head and rerun the guard."""
    slug = f"{repo_owner}/{repo_name}"
    config = load_config()
    if config.repo(slug) is None:
        return fail(f"❌ Oracle checks refused: {slug} is not configured")
    token = await mint_oracle_token(config, repo_owner, repo_name)
    async with open_api(token, repo_owner, repo_name) as api:
        result = await post_oracle_checks(slug, pr_number, config=config, api=api)
    return _render(slug, pr_number, result)
