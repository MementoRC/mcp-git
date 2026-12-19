"""Poster hardening from the #398 review: base moves, idempotency, paging, scope."""

from mcp_server_git.oracle.poster import post_oracle_checks

from .conftest import HEAD, SLUG, guard_run, review


async def _post(oracle_config, api, slug: str = SLUG):
    return await post_oracle_checks(slug, 5, config=oracle_config, api=api)


def _check(name: str, app_id: int, conclusion: str = "success") -> dict:
    return {
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "app": {"id": app_id},
    }


async def test_post_oracle_checks_refuses_when_base_branch_changes_before_posting(
    fake, api, oracle_config
):
    fake.bases = ["main", "release"]
    result = await _post(oracle_config, api)
    assert "base branch changed" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_owner_review_dismissed_on_later_page(
    fake, api, oracle_config
):
    others = [review("COMMENTED", id=i, login="x") for i in range(2, 101)]
    fake.reviews = [
        review("APPROVED", id=1),
        *others,
        review("DISMISSED", id=101, at="2026-01-03T00:00:00Z"),
    ]
    result = await _post(oracle_config, api)
    assert "DISMISSED" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_changes_requested_on_second_page(
    fake, api, oracle_config
):
    others = [review("COMMENTED", id=i, login="x") for i in range(2, 101)]
    fake.reviews = [
        review("APPROVED", id=1),
        *others,
        review("CHANGES_REQUESTED", id=101, at="2026-01-03T00:00:00Z"),
    ]
    result = await _post(oracle_config, api)
    assert "CHANGES_REQUESTED" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_only_non_owner_approved(
    fake, api, oracle_config
):
    fake.reviews = [review("APPROVED", login="someone-else")]
    result = await _post(oracle_config, api)
    assert "no review by owner" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_accepts_owner_login_when_case_differs(
    fake, api, oracle_config
):
    fake.reviews = [review("APPROVED", login="ACME")]
    assert (await _post(oracle_config, api)).ok


async def test_post_oracle_checks_refuses_when_repo_owner_is_organization(
    fake, api, oracle_config
):
    fake.owner_type = "Organization"
    result = await _post(oracle_config, api)
    assert "organization" in result.refusal
    assert fake.posts == []


async def test_post_oracle_checks_refuses_when_api_bound_to_other_repo(
    fake, api, oracle_config
):
    api.slug = "acme/other"
    result = await _post(oracle_config, api)
    assert "bound to acme/other" in result.refusal
    assert fake.pr_reads == 0


async def test_post_oracle_checks_posts_only_missing_check_when_one_already_succeeded(
    fake, api, oracle_config
):
    fake.check_runs = [_check("oracle-audit", oracle_config.app_id)]
    result = await _post(oracle_config, api)
    assert result.posted == ("cross-model-review",)
    assert result.skipped == ("oracle-audit",)
    names = [b["name"] for kind, b in fake.posts if kind == "check-run"]
    assert names == ["cross-model-review"]


async def test_post_oracle_checks_reposts_when_existing_success_is_from_other_app(
    fake, api, oracle_config
):
    fake.check_runs = [_check(n, 1) for n in ("oracle-audit", "cross-model-review")]
    result = await _post(oracle_config, api)
    assert len(result.posted) == 2


async def test_post_oracle_checks_reposts_when_existing_check_failed(
    fake, api, oracle_config
):
    fake.check_runs = [_check("oracle-audit", oracle_config.app_id, "failure")]
    assert "oracle-audit" in (await _post(oracle_config, api)).posted


async def test_post_oracle_checks_ignores_guard_run_of_other_event_when_selecting(
    fake, api, oracle_config
):
    fake.runs = [
        guard_run(11, "2026-01-01T00:00:00Z"),
        guard_run(99, "2026-03-01T00:00:00Z", event="push"),
    ]
    assert (await _post(oracle_config, api)).rerun_run_id == 11


async def test_post_oracle_checks_ignores_guard_run_of_other_pr_when_selecting(
    fake, api, oracle_config
):
    fake.runs = [
        guard_run(11, "2026-01-01T00:00:00Z"),
        guard_run(99, "2026-03-01T00:00:00Z", pull_requests=[{"number": 6}]),
    ]
    assert (await _post(oracle_config, api)).rerun_run_id == 11


async def test_post_oracle_checks_reports_no_guard_run_when_head_differs(
    fake, api, oracle_config
):
    fake.runs = [guard_run(11, "2026-01-01T00:00:00Z", head_sha="d" * 40)]
    result = await _post(oracle_config, api)
    assert result.rerun_error == "no guard run for head"
    assert result.head_sha == HEAD
