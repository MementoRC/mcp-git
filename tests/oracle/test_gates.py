"""Pure gate functions (#398)."""

import pytest

from mcp_server_git.oracle.gates import (
    name_allowed,
    owner_approved,
    rulesets_active,
    select_guard_run,
)
from mcp_server_git.oracle.github_api import OracleApiError

from .conftest import HEAD, review


def test_name_allowed_returns_none_when_name_is_in_allowlist():
    assert name_allowed("oracle-audit") is None
    assert name_allowed("cross-model-review") is None


@pytest.mark.parametrize("name", ["build", "Oracle-Audit", "oracle-audit ", ""])
def test_name_allowed_returns_reason_when_name_is_outside_allowlist(name):
    assert name_allowed(name) is not None


def test_owner_approved_returns_none_when_latest_review_approves_head():
    assert owner_approved([review("APPROVED")], "acme", HEAD) is None


def test_owner_approved_returns_reason_when_owner_has_no_review():
    assert "no review" in owner_approved([], "acme", HEAD)


def test_owner_approved_returns_reason_when_review_is_commented():
    assert owner_approved([review("COMMENTED")], "acme", HEAD) is not None


def test_owner_approved_returns_reason_when_changes_requested_after_approval():
    reviews = [
        review("APPROVED", id=1, at="2026-01-01T00:00:00Z"),
        review("CHANGES_REQUESTED", id=2, at="2026-01-02T00:00:00Z"),
    ]
    assert "CHANGES_REQUESTED" in owner_approved(reviews, "acme", HEAD)


def test_owner_approved_returns_reason_when_commit_id_is_stale():
    assert "current head" in owner_approved(
        [review("APPROVED", "b" * 40)], "acme", HEAD
    )


def test_owner_approved_ignores_other_reviewers_when_owner_approved_earlier():
    other = {**review("CHANGES_REQUESTED", id=9, at="2026-02-01T00:00:00Z")}
    other["user"] = {"login": "someone"}
    assert owner_approved([review("APPROVED"), other], "acme", HEAD) is None


async def _fetch_active(_id: int) -> dict:
    return {"enforcement": "active"}


async def test_rulesets_active_returns_reason_when_rules_are_empty():
    assert await rulesets_active([], _fetch_active) is not None


async def test_rulesets_active_returns_none_when_every_ruleset_is_active():
    rules = [{"ruleset_id": 1}, {"ruleset_id": 1}, {"ruleset_id": 2}]
    assert await rulesets_active(rules, _fetch_active) is None


async def test_rulesets_active_returns_reason_when_one_ruleset_is_disabled():
    async def fetch(ruleset_id: int) -> dict:
        return {"enforcement": "disabled" if ruleset_id == 2 else "active"}

    rules = [{"ruleset_id": 1}, {"ruleset_id": 2}]
    assert "ruleset 2" in await rulesets_active(rules, fetch)


async def test_rulesets_active_returns_reason_when_fetch_fails():
    async def fetch(_id: int) -> dict:
        raise OracleApiError("rulesets/1: HTTP 404")

    assert "could not be fetched" in await rulesets_active([{"ruleset_id": 1}], fetch)


async def test_rulesets_active_returns_reason_when_rule_lacks_ruleset_id():
    assert await rulesets_active([{"type": "x"}], _fetch_active) is not None


def test_select_guard_run_returns_reason_when_no_runs():
    assert select_guard_run([]) == (None, "no guard run for head")


def test_select_guard_run_returns_reason_when_newest_run_in_progress():
    runs = [
        {"id": 1, "status": "completed", "created_at": "2026-01-01T00:00:00Z"},
        {"id": 2, "status": "in_progress", "created_at": "2026-01-02T00:00:00Z"},
    ]
    assert select_guard_run(runs) == (None, "guard run still in progress")


def test_select_guard_run_returns_newest_when_all_completed():
    runs = [
        {"id": 2, "status": "completed", "created_at": "2026-01-02T00:00:00Z"},
        {"id": 1, "status": "completed", "created_at": "2026-01-01T00:00:00Z"},
    ]
    run, reason = select_guard_run(runs)
    assert run["id"] == 2
    assert reason is None
