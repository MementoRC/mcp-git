"""Oracle approver tool definition (issue #398).

Kept apart from ``registry_github.py`` (size budget).
"""

from ..oracle.tool import GitHubPostOracleChecks, github_post_oracle_checks
from .interface import ToolDefinition


def oracle_tool_definitions() -> list[ToolDefinition]:
    """ToolDefinitions for the oracle approver poster."""
    return [
        ToolDefinition(
            name="github_post_oracle_checks",
            implementation=github_post_oracle_checks,
            description=(
                "MUTATING: posts the oracle-audit and cross-model-review check runs "
                "(GitHub App) on a PR's head commit, then re-runs the repo's guard "
                "workflow run. Posts nothing unless the owner's latest review is an "
                "approval of that exact commit and the base branch's rulesets are "
                "active. Takes only repo and PR number; refusals name the failed gate."
            ),
            schema=GitHubPostOracleChecks.model_json_schema(),
            domain="github",
            complexity="focused",
        )
    ]
