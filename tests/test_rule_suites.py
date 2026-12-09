"""Read-only rule-suites tools (ruleset insights, bypass and merge audit)."""

from unittest.mock import MagicMock

import pytest

from mcp_server_git.github._tool import TOOL_MARKER
from mcp_server_git.github.rule_suites import (
    github_get_rule_suite,
    github_list_rule_suites,
)
from mcp_server_git.lean.interface import GitLeanInterface
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._fake_github_api import VALID_PAT, serve_fake_api

REPO = {"repo_owner": "acme", "repo_name": "widget"}
LIST_PATH = "/repos/acme/widget/rulesets/rule-suites"
SUITES = [
    {
        "id": 11,
        "actor_name": "ci-bot",
        "before_sha": "a" * 40,
        "after_sha": "b1c2d3e4f5" + "0" * 30,
        "ref": "refs/heads/main",
        "result": "pass",
        "evaluation_result": "pass",
        "pushed_at": "2026-12-01T10:00:00Z",
    },
    {
        "id": 12,
        "actor_name": "owner",
        "before_sha": "b" * 40,
        "after_sha": "c9d8e7f6a5" + "0" * 30,
        "ref": "refs/heads/main",
        "result": "bypass",
        "evaluation_result": "fail",
        "pushed_at": "2026-12-02T10:00:00Z",
    },
]
DETAIL = {
    **SUITES[1],
    "rule_evaluations": [
        {
            "rule_source": {"type": "ruleset", "id": 5, "name": "oracle-ruleset"},
            "enforcement": "active",
            "result": "fail",
            "rule_type": "required_status_checks",
            "details": "oracle check missing",
        },
        {
            "rule_source": {"type": "protected_branch", "id": None, "name": None},
            "enforcement": "active",
            "result": "pass",
            "rule_type": "pull_request",
        },
    ],
}


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", VALID_PAT)


async def test_github_list_rule_suites_returns_compact_lines_when_api_lists_suites(
    monkeypatch,
):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (200, SUITES)
        result = await github_list_rule_suites(
            **REPO, ref="refs/heads/main", time_period="week", rule_suite_result="all"
        )
    lines = result.splitlines()
    assert lines[0] == "2 rule suites for acme/widget"
    assert lines[2] == (
        "12 owner bbbbbbbbbbbb..c9d8e7f6a500 refs/heads/main result=bypass "
        "evaluation_result=fail pushed_at=2026-12-02T10:00:00Z"
    )
    assert fake.queries[LIST_PATH] == {
        "ref": "refs/heads/main",
        "time_period": "week",
        "rule_suite_result": "all",
        "per_page": "30",
        "page": "1",
    }


@pytest.mark.parametrize("param", ["after_sha", "head_sha"])
async def test_github_list_rule_suites_keeps_matching_suite_when_sha_filter_is_given(
    monkeypatch, param
):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (200, SUITES)
        result = await github_list_rule_suites(**REPO, **{param: "C9D8E7"})
    assert result.splitlines()[0] == "1 rule suites for acme/widget"
    assert "12 owner" in result
    assert "11 ci-bot" not in result
    assert fake.queries[LIST_PATH]["per_page"] == "100"


async def test_github_list_rule_suites_reports_none_when_sha_matches_nothing(
    monkeypatch,
):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (200, SUITES)
        result = await github_list_rule_suites(**REPO, after_sha="deadbeef")
    assert result == "0 rule suites matching sha deadbeef for acme/widget"


async def test_github_list_rule_suites_returns_failure_when_sha_aliases_disagree():
    result = await github_list_rule_suites(**REPO, after_sha="aaa", head_sha="bbb")
    assert isinstance(result, ToolFailure)


async def test_github_list_rule_suites_returns_failure_when_sha_filtered_body_is_not_list(
    monkeypatch,
):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (200, {"message": "odd"})
        result = await github_list_rule_suites(**REPO, after_sha="c9d8e7")
    assert isinstance(result, ToolFailure)
    assert "not a list" in result


async def test_github_list_rule_suites_scans_every_page_when_a_page_has_a_match(
    monkeypatch,
):
    full_page = [SUITES[1]] + [{**SUITES[0], "id": 100 + i} for i in range(99)]
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (200, full_page)
        result = await github_list_rule_suites(**REPO, after_sha="c9d8e7")
    assert result.splitlines()[0] == "5 rule suites for acme/widget"
    assert fake.count(LIST_PATH) == 5


async def test_github_list_rule_suites_uses_longer_sha_when_aliases_nest(monkeypatch):
    other = {**SUITES[1], "id": 13, "after_sha": "c9d8e7ffff" + "0" * 30}
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (200, [SUITES[1], other])
        result = await github_list_rule_suites(
            **REPO, after_sha="c9d8", head_sha="c9d8e7f6a5"
        )
    assert result.splitlines()[0] == "1 rule suites for acme/widget"
    assert "12 owner" in result


async def test_github_list_rule_suites_returns_failure_when_api_denies(monkeypatch):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[LIST_PATH] = (403, {"message": "Forbidden"})
        result = await github_list_rule_suites(**REPO)
    assert isinstance(result, ToolFailure)
    assert "403" in result


async def test_github_get_rule_suite_lists_each_rule_when_suite_exists(monkeypatch):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[f"{LIST_PATH}/12"] = (200, DETAIL)
        result = await github_get_rule_suite(**REPO, rule_suite_id=12)
    lines = result.splitlines()
    assert lines[0].startswith("Rule suite 12 owner ")
    assert lines[1] == "rule_evaluations (2):"
    assert lines[2] == (
        "  source=ruleset:oracle-ruleset(5) type=required_status_checks "
        "enforcement=active result=fail details=oracle check missing"
    )
    assert "details=" not in lines[3]


async def test_github_get_rule_suite_returns_failure_when_suite_is_missing(monkeypatch):
    async with serve_fake_api(monkeypatch) as fake:
        fake.responses[f"{LIST_PATH}/99"] = (404, {"message": "Not Found"})
        result = await github_get_rule_suite(**REPO, rule_suite_id=99)
    assert isinstance(result, ToolFailure)
    assert "404" in result


def test_registry_wraps_rule_suite_tools_read_only_when_enumerated():
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())
    tools = {
        n: iface.tool_registry[n] for n in iface.tool_registry if "rule_suite" in n
    }
    assert sorted(tools) == ["github_get_rule_suite", "github_list_rule_suites"]
    for tool in tools.values():
        assert getattr(tool.implementation, TOOL_MARKER, False)
        assert not tool.requires_owner
        assert not tool.merges_pr
        assert {"rule suite", "bypass", "merge audit", "ruleset insights"} <= set(
            tool.keywords
        )
