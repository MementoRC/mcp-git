"""Merge-queue re-posting at the merge-group commit (#398 phase 2)."""

from mcp_server_git.oracle.merge_queue import parse_queue_refs
from mcp_server_git.oracle.timer import run_once

from .conftest import HEAD, TOKEN, guard_run
from .fake_phase2 import ACCEPTANCE_SOURCE, GROUP, config_for

OTHER = "e" * 40


async def _mint(*_):
    return TOKEN


def _group_run(run_id: int = 21):
    return guard_run(
        run_id,
        "2026-01-03T00:00:00Z",
        event="merge_group",
        head_sha=GROUP,
        pull_requests=[],
    )


def _queue(lines):
    return [line for line in lines if line.kind == "queue"]


def test_parse_queue_refs_returns_entries_when_refs_are_well_formed():
    refs = [
        {
            "ref": f"refs/heads/gh-readonly-queue/release/1.x/pr-7-{HEAD}",
            "object": {"sha": GROUP},
        },
        {
            "ref": "refs/heads/gh-readonly-queue/main/pr-x-" + HEAD,
            "object": {"sha": GROUP},
        },
        {"ref": f"refs/heads/gh-readonly-queue/main/pr-8-{HEAD}", "object": {}},
    ]
    [entry] = parse_queue_refs(refs)
    assert (entry.base, entry.number, entry.head_sha, entry.group_sha) == (
        "release/1.x",
        7,
        HEAD,
        GROUP,
    )


async def test_run_once_posts_at_group_sha_when_queue_pr_is_not_applicable(
    fake2, oracle_config
):
    fake2.reviews = []
    fake2.queue_ref(5, HEAD, GROUP)
    fake2.runs = [*fake2.runs, _group_run()]
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    assert [line.result for line in _queue(lines)] == ["posted"]
    at_group = [b for b in fake2.check_posts if b["head_sha"] == GROUP]
    assert sorted(b["name"] for b in at_group) == ["cross-model-review", "oracle-audit"]
    assert {b["output"]["summary"] for b in at_group} == {
        "not applicable: no protected paths changed"
    }
    assert ("rerun", {"run_id": 21}) in fake2.posts


async def test_run_once_posts_at_group_sha_when_protected_pr_is_owner_approved(
    fake2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    fake2.queue_ref(5, HEAD, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    assert [line.decision for line in _queue(lines)] == ["protected"]
    assert {b["head_sha"] for b in fake2.check_posts} == {HEAD, GROUP}


async def test_run_once_posts_nothing_at_group_when_protected_pr_lacks_approval(
    fake2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    fake2.reviews = []
    fake2.queue_ref(5, HEAD, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    assert [line.result for line in _queue(lines)] == ["not_ready"]
    assert fake2.check_posts == []
    assert not any(line.is_error for line in lines)


async def test_run_once_uses_full_gate_when_group_diff_touches_a_protected_path(
    fake2, oracle_config
):
    fake2.reviews = []
    fake2.group_files = [{"filename": "tests/acceptance/other_pr.py"}]
    fake2.queue_ref(5, HEAD, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    [entry] = _queue(lines)
    assert (entry.decision, entry.result) == ("protected", "not_ready")
    assert GROUP not in {b["head_sha"] for b in fake2.check_posts}
    assert {b["head_sha"] for b in fake2.check_posts} == {HEAD}


async def test_run_once_posts_nothing_at_group_when_approved_pr_is_batched_with_a_sibling(
    fake2, oracle_config
):
    fake2.changed = [{"filename": "tests/acceptance/own.py"}]
    fake2.group_files = [
        {"filename": "tests/acceptance/own.py"},
        {"filename": "tests/acceptance/sibling.py"},
    ]
    fake2.queue_ref(5, HEAD, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    [entry] = _queue(lines)
    assert (entry.decision, entry.result) == ("protected", "not_ready")
    assert "sibling.py" in entry.detail
    assert GROUP not in {b["head_sha"] for b in fake2.check_posts}


async def test_run_once_makes_no_queue_posts_when_ref_sha_is_not_the_pr_head(
    fake2, oracle_config
):
    fake2.reviews = []
    fake2.queue_ref(5, OTHER, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    [entry] = _queue(lines)
    assert entry.result == "not_ready"
    assert "not the commit this queue entry was made from" in entry.detail
    assert len(fake2.check_posts) == 2  # the PR sweep's own pair; none from the queue
    assert {b["head_sha"] for b in fake2.check_posts} == {HEAD}


async def test_run_once_makes_no_queue_posts_when_target_branch_differs_from_pr_base(
    fake2, oracle_config
):
    fake2.reviews = []
    fake2.queue_ref(5, HEAD, GROUP, base="release")
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    [entry] = _queue(lines)
    assert entry.result == "not_ready"
    assert "not the queue's target branch" in entry.detail
    assert len(fake2.check_posts) == 2  # the PR sweep's own pair; none from the queue
    assert {b["head_sha"] for b in fake2.check_posts} == {HEAD}


async def test_run_once_skips_queue_entry_when_its_pr_is_not_open(fake2, oracle_config):
    fake2.reviews = []
    fake2.queue_ref(9, HEAD, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, mint=_mint)
    assert _queue(lines) == []


async def test_run_once_posts_once_when_queue_checks_already_passed_at_group_sha(
    fake2, oracle_config
):
    fake2.reviews = []
    fake2.remember_posts = True
    fake2.queue_ref(5, HEAD, GROUP)
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    await run_once(config, mint=_mint)
    count = len(fake2.check_posts)
    again = await run_once(config, mint=_mint)
    assert len(fake2.check_posts) == count
    assert {line.result for line in again} == {"unchanged"}
