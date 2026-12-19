"""Fixes from the PR #401 review: paging, slash branches, empty rerun body, locks."""

import asyncio
import os

import pytest

from mcp_server_git.identity.config import IdentityError, require_strict_private_key
from mcp_server_git.oracle.config import OracleConfigError, load_config
from mcp_server_git.oracle.poster import post_oracle_checks

from .conftest import SLUG, guard_run
from .test_config import _write


async def test_post_oracle_checks_reruns_guard_when_run_is_on_second_page(
    fake, api, oracle_config
):
    others = [guard_run(i, "2026-01-01T00:00:00Z") for i in range(100, 200)]
    for run in others:
        run["pull_requests"] = [{"number": 99}]
    fake.runs = [*others, guard_run(12, "2026-01-02T00:00:00Z")]
    result = await post_oracle_checks(SLUG, 5, config=oracle_config, api=api)
    assert result.rerun_run_id == 12
    assert result.rerun_error is None


async def test_post_oracle_checks_reports_rerun_when_github_answers_empty_body(
    fake, api, oracle_config
):
    result = await post_oracle_checks(SLUG, 5, config=oracle_config, api=api)
    assert result.rerun_error is None
    assert ("rerun", {"run_id": 12}) in fake.posts


async def test_get_branch_rules_returns_rules_when_base_name_has_slash(fake, api):
    assert await api.get_branch_rules("release/1.x") == fake.rules


async def test_post_oracle_checks_posts_once_when_calls_overlap(
    fake, api, oracle_config
):
    fake.remember_posts = True
    call = post_oracle_checks(SLUG, 5, config=oracle_config, api=api)
    await asyncio.gather(
        call, post_oracle_checks(SLUG, 5, config=oracle_config, api=api)
    )
    assert [kind for kind, _ in fake.posts].count("check-run") == 2


def test_load_config_raises_when_repo_slug_duplicated_in_other_case(tmp_path, key_file):
    extra = '\n[[repos]]\nslug = "ACME/Widgets"\nguard_workflow = "other.yml"\n'
    with pytest.raises(OracleConfigError, match="duplicate repo slug"):
        load_config(_write(tmp_path, key_file, extra))


def test_require_strict_private_key_raises_when_key_is_fifo_without_writer(tmp_path):
    fifo = tmp_path / "key.pem"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(IdentityError, match="not a regular file"):
        require_strict_private_key("oracle", fifo)
