"""Typed identity refusals reach the caller as ToolFailure (issue #366).

Real TOML and env files in ``tmp_path``; a local aiohttp server plays GitHub.
"""

import importlib
from pathlib import Path

import pytest

from mcp_server_git.github._tool import github_tool
from mcp_server_git.identity.refusal import (
    IDENTITY_UNAVAILABLE,
    NO_AGENT_IDENTITY,
    OWNER_CREDENTIAL_REJECTED,
    OWNER_OPERATION_REFUSED,
)
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._fake_github_api import VALID_PAT, serve_fake_api

REPO = {"repo_owner": "acme", "repo_name": "widget"}
OWNER_LOGIN = "octo-owner"

# One representative tool per module group: (module, function, arguments).
TOOLS = [
    ("github.issues", "github_get_issue", {**REPO, "issue_number": 1}),
    ("github.issue_search", "github_search_issues", {**REPO, "query": "x"}),
    (
        "github.issue_comments",
        "github_list_issue_comments",
        {**REPO, "issue_number": 1},
    ),
    (
        "github.issue_labels",
        "github_add_issue_labels",
        {**REPO, "issue_number": 1, "labels": ["a"]},
    ),
    ("github.labels", "github_list_labels", REPO),
    ("github.pr", "github_get_pr_details", {**REPO, "pr_number": 1}),
    ("github.pr_actions", "github_merge_pr", {**REPO, "pr_number": 1}),
    ("github.pr_diff", "github_get_pr_diff", {**REPO, "pr_number": 1}),
    ("github.pr_reviews", "github_get_pr_reviews", {**REPO, "pr_number": 1}),
    ("github.pr_review_list", "github_list_pr_reviews", {**REPO, "pr_number": 1}),
    (
        "github.pr_check_rerun",
        "github_rerun_failed_pr_checks",
        {**REPO, "pr_number": 1},
    ),
    ("github.review_threads", "github_list_review_threads", {**REPO, "pr_number": 1}),
    ("github.releases", "github_get_release", {**REPO, "release_id": 1}),
    ("github.release_assets", "github_list_release_assets", {**REPO, "release_id": 1}),
    ("github.permissions", "github_get_branch_protection", {**REPO, "branch": "main"}),
    ("github.repos", "github_get_repo_settings", REPO),
    ("github.security", "github_get_vulnerability_alerts", REPO),
    ("github.scanning", "github_list_rulesets", REPO),
    ("github.workflows", "github_get_workflow_run", {**REPO, "run_id": 1}),
    ("github.workflow_actions", "github_cancel_workflow_run", {**REPO, "run_id": 1}),
    (
        "github.workflow_dispatch",
        "github_dispatch_workflow",
        {**REPO, "workflow_id": "ci.yml"},
    ),
    ("github.ci_logs", "github_get_job_logs", {**REPO, "job_id": 1}),
    ("github.contents", "github_get_content", {**REPO, "path": "README.md"}),
    ("github.fork_pr_approval", "github_get_fork_pr_approval", REPO),
    ("github.actions_policies", "github_get_actions_policy", {**REPO, "policy_id": 1}),
    (
        "github.graphql_query",
        "github_graphql_query",
        {**REPO, "query": "query { viewer { login } }"},
    ),
    (
        "github.projects",
        "github_project_list_items",
        {"owner": "acme", "owner_type": "user", "project_number": 1},
    ),
    (
        "azure.check_run_logs",
        "azure_get_logs_for_check_run",
        {**REPO, "check_run_id": 1},
    ),
]


def _config(tmp_path: Path, monkeypatch, body: str) -> None:
    cfg = tmp_path / "identities.toml"
    cfg.write_text(body)
    monkeypatch.setenv("MCP_GIT_IDENTITIES", str(cfg))


def _bot_config(tmp_path: Path, monkeypatch, strict: bool) -> None:
    env_file = tmp_path / "bot.env"
    env_file.write_text(f"GITHUB_TOKEN={VALID_PAT}\n")
    _config(
        tmp_path,
        monkeypatch,
        f'[policy]\nstrict = {str(strict).lower()}\nowner_logins = ["Octo-Owner"]\n\n'
        f'[identities.bot]\nenv_file = "{env_file}"\ndefault = true\n',
    )


async def _call(module: str, name: str, arguments: dict):
    tool = getattr(importlib.import_module(f"mcp_server_git.{module}"), name)
    return await tool(**arguments)


@pytest.mark.parametrize(
    ("module", "name", "arguments"), TOOLS, ids=[t[1] for t in TOOLS]
)
async def test_tool_returns_typed_failure_when_strict_mode_has_no_identity(
    module, name, arguments, tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch, "[policy]\nstrict = true\n")
    monkeypatch.setenv("GITHUB_TOKEN", VALID_PAT)
    result = await _call(module, name, arguments)
    assert isinstance(result, ToolFailure)
    assert result.startswith(NO_AGENT_IDENTITY)
    assert VALID_PAT not in result


async def test_tool_returns_typed_failure_when_identity_env_file_is_missing(
    tmp_path, monkeypatch
):
    missing = tmp_path / "absent.env"
    _config(
        tmp_path,
        monkeypatch,
        f'[identities.bot]\nenv_file = "{missing}"\ndefault = true\n',
    )
    result = await _call(
        "github.issues", "github_get_issue", {**REPO, "issue_number": 1}
    )
    assert isinstance(result, ToolFailure)
    assert result.startswith(IDENTITY_UNAVAILABLE)


async def test_tool_returns_typed_failure_when_owner_credential_is_rejected(
    tmp_path, monkeypatch
):
    _bot_config(tmp_path, monkeypatch, strict=True)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = OWNER_LOGIN
        result = await _call(
            "github.issues", "github_get_issue", {**REPO, "issue_number": 1}
        )
    assert isinstance(result, ToolFailure)
    assert result.startswith(OWNER_CREDENTIAL_REJECTED)
    assert VALID_PAT not in result


async def test_tool_returns_typed_failure_when_operation_is_owner_only(
    tmp_path, monkeypatch
):
    _bot_config(tmp_path, monkeypatch, strict=False)
    async with serve_fake_api(monkeypatch) as fake:
        fake.logins[VALID_PAT] = "agent-bot"
        result = await _call(
            "github.permissions",
            "github_update_branch_protection",
            {**REPO, "branch": "main"},
        )
    assert isinstance(result, ToolFailure)
    assert result.startswith(OWNER_OPERATION_REFUSED)
    assert [p for _m, p in fake.requests if p.startswith("/repos/")] == []


async def test_github_tool_returns_redacted_failure_when_tool_raises_with_token():
    @github_tool("testing")
    async def broken() -> str:
        raise RuntimeError(f"boom with {VALID_PAT}")

    result = await broken()
    assert isinstance(result, ToolFailure)
    assert result == "❌ Error testing: boom with [REDACTED]"
