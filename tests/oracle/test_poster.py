"""post_oracle_checks end to end against the fake GitHub (#398)."""

from mcp_server_git.oracle.poster import post_oracle_checks

from .conftest import HEAD, SLUG, guard_run, review


async def _post(oracle_config, api, slug: str = SLUG):
    return await post_oracle_checks(slug, 5, config=oracle_config, api=api)


async def test_post_oracle_checks_posts_both_checks_and_reruns_newest_when_gates_pass(
    fake, api, oracle_config
):
    result = await _post(oracle_config, api)

    assert result.ok
    assert result.posted == ("cross-model-review", "oracle-audit")
    assert result.rerun_run_id == 12
    checks = [body for kind, body in fake.posts if kind == "check-run"]
    assert {c["name"] for c in checks} == {"oracle-audit", "cross-model-review"}
    assert all(c["head_sha"] == HEAD and c["conclusion"] == "success" for c in checks)
    assert fake.posts[-1] == ("rerun", {"run_id": 12})


async def test_post_oracle_checks_refuses_when_owner_review_is_not_approved(
    fake, api, oracle_config
):
    fake.reviews = [review("COMMENTED")]
    result = await _post(oracle_config, api)
    assert result.refusal and fake.posts == []


async def test_post_oracle_checks_refuses_when_latest_owner_review_requests_changes(
    fake, api, oracle_config
):
    fake.reviews = [
        review("APPROVED", id=1, at="2026-01-01T00:00:00Z"),
        review("CHANGES_REQUESTED", id=2, at="2026-01-02T00:00:00Z"),
    ]
    result = await _post(oracle_config, api)
    assert "CHANGES_REQUESTED" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_approval_is_on_stale_commit(
    fake, api, oracle_config
):
    fake.reviews = [review("APPROVED", "b" * 40)]
    result = await _post(oracle_config, api)
    assert "current head" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_ruleset_is_inactive(
    fake, api, oracle_config
):
    fake.rulesets = {7: {"enforcement": "evaluate"}}
    result = await _post(oracle_config, api)
    assert "enforcement" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_branch_has_no_rulesets(
    fake, api, oracle_config
):
    fake.rules = []
    result = await _post(oracle_config, api)
    assert "no rules" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_ruleset_fetch_fails(
    fake, api, oracle_config
):
    fake.rulesets = {}
    result = await _post(oracle_config, api)
    assert "could not be fetched" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_head_moves_before_posting(
    fake, api, oracle_config
):
    fake.heads = [HEAD, "c" * 40]
    result = await _post(oracle_config, api)
    assert "head moved" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_repo_is_not_configured(
    fake, api, oracle_config
):
    result = await _post(oracle_config, api, "acme/other")
    assert "not configured" in result.refusal
    assert fake.pr_reads == 0


async def test_post_oracle_checks_reports_rerun_error_when_no_guard_run(
    fake, api, oracle_config
):
    fake.runs = []
    result = await _post(oracle_config, api)
    assert result.refusal is None and not result.ok
    assert result.rerun_error == "no guard run for head"
    assert len(result.posted) == 2


async def test_post_oracle_checks_reports_rerun_error_when_guard_run_in_progress(
    fake, api, oracle_config
):
    fake.runs = [guard_run(3, "2026-02-01", status="in_progress")]
    result = await _post(oracle_config, api)
    assert result.rerun_error == "guard run still in progress"
    assert ("rerun", {"run_id": 3}) not in fake.posts
