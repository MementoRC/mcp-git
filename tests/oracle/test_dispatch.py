"""The 'not applicable' path and the dispatch to the full gate (#398 phase 2)."""

from mcp_server_git.oracle.applicability import NOT_APPLICABLE_SUMMARY, decide
from mcp_server_git.oracle.dispatch import post_for_pr

from .conftest import HEAD, SLUG
from .fake_phase2 import ACCEPTANCE_SOURCE, GUARD_SOURCE, config_for

MOVED = "d" * 40


async def _post(api, config):
    pr = await api.get_pr(5)
    repo = config.repo(SLUG)
    decision = await decide(api, repo, 5, pr)
    return await post_for_pr(SLUG, 5, pr, decision, config=config, api=api)


async def test_post_for_pr_posts_success_with_exact_summary_when_nothing_protected(
    fake2, api2, oracle_config
):
    fake2.reviews = []  # no owner approval is needed on this path
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.ok
    assert result.posted == ("cross-model-review", "oracle-audit")
    bodies = fake2.check_posts
    assert {b["output"]["summary"] for b in bodies} == {NOT_APPLICABLE_SUMMARY}
    assert {b["conclusion"] for b in bodies} == {"success"}
    assert {b["head_sha"] for b in bodies} == {HEAD}
    assert NOT_APPLICABLE_SUMMARY == "not applicable: no protected paths changed"


async def test_post_for_pr_reruns_guard_when_not_applicable_checks_are_posted(
    fake2, api2, oracle_config
):
    fake2.reviews = []
    result = await _post(api2, config_for(oracle_config, GUARD_SOURCE))
    assert result.rerun_run_id == 12
    assert ("rerun", {"run_id": 12}) in fake2.posts


async def test_post_for_pr_uses_full_gate_when_a_protected_path_changed(
    fake2, api2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.ok
    summaries = {b["output"]["summary"] for b in fake2.check_posts}
    assert summaries == {
        "Posted after the owner approved this exact commit and the rulesets were active."
    }


def _na_success(name: str) -> dict:
    return {
        "name": name,
        "status": "completed",
        "conclusion": "success",
        "app": {"id": 6065931},
        "output": {"summary": NOT_APPLICABLE_SUMMARY},
    }


async def test_post_for_pr_posts_both_checks_when_only_not_applicable_successes_exist(
    fake2, api2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    fake2.check_runs = [_na_success(n) for n in ("oracle-audit", "cross-model-review")]
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.ok
    assert result.skipped == ()
    assert [b["conclusion"] for b in fake2.check_posts] == ["success", "success"]


async def test_post_for_pr_fails_stale_not_applicable_checks_when_full_gate_refuses(
    fake2, api2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    fake2.reviews = []
    fake2.check_runs = [_na_success(n) for n in ("oracle-audit", "cross-model-review")]
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "no review by owner" in result.refusal
    assert "failed stale not-applicable checks" in result.refusal
    assert {b["conclusion"] for b in fake2.check_posts} == {"failure"}
    assert {b["head_sha"] for b in fake2.check_posts} == {HEAD}


async def test_post_for_pr_posts_nothing_when_refused_and_no_stale_check_exists(
    fake2, api2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    fake2.reviews = []
    await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert fake2.check_posts == []


async def test_post_for_pr_refuses_as_not_ready_when_protected_and_owner_has_not_approved(
    fake2, api2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    fake2.reviews = []
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "no review by owner" in result.refusal
    assert not result.error
    assert fake2.check_posts == []


async def test_post_for_pr_uses_full_gate_when_source_file_is_missing_at_base(
    fake2, api2, oracle_config
):
    fake2.files.clear()
    fake2.reviews = []
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "no review by owner" in result.refusal
    assert fake2.check_posts == []


async def test_post_for_pr_refuses_when_head_moved_before_the_post_on_na_path(
    fake2, api2, oracle_config
):
    fake2.reviews = []
    fake2.heads = [HEAD, MOVED]
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "moved" in result.refusal
    assert fake2.check_posts == []


async def test_post_for_pr_refuses_when_base_branch_changed_on_na_path(
    fake2, api2, oracle_config
):
    fake2.reviews = []
    fake2.bases = ["main", "release"]
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "moved" in result.refusal
    assert fake2.check_posts == []


async def test_post_for_pr_refuses_when_ruleset_is_not_active_on_na_path(
    fake2, api2, oracle_config
):
    fake2.reviews = []
    fake2.rulesets[7] = {"enforcement": "evaluate"}
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "enforcement" in result.refusal
    assert fake2.check_posts == []


async def test_post_for_pr_refuses_when_repo_is_organization_owned_on_na_path(
    fake2, api2, oracle_config
):
    fake2.reviews = []
    fake2.owner_type = "Organization"
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.refusal and "organization" in result.refusal
    assert fake2.check_posts == []


async def test_post_for_pr_posts_only_missing_check_when_one_already_passed_on_na_path(
    fake2, api2, oracle_config
):
    fake2.reviews = []
    fake2.check_runs = [
        {
            "name": "oracle-audit",
            "status": "completed",
            "conclusion": "success",
            "app": {"id": 6065931},
        }
    ]
    result = await _post(api2, config_for(oracle_config, ACCEPTANCE_SOURCE))
    assert result.skipped == ("oracle-audit",)
    assert [b["name"] for b in fake2.check_posts] == ["cross-model-review"]


async def test_post_for_pr_refuses_when_repo_is_not_configured_on_na_path(
    fake2, api2, oracle_config
):
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    pr = await api2.get_pr(5)
    decision = await decide(api2, config.repo(SLUG), 5, pr)
    result = await post_for_pr("acme/other", 5, pr, decision, config=config, api=api2)
    assert result.refusal and "not configured" in result.refusal
    assert fake2.check_posts == []
