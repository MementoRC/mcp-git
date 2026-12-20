"""Applicability decisions read at the base commit (#398 phase 2)."""

import pytest

from mcp_server_git.oracle.applicability import decide
from mcp_server_git.oracle.config import OracleRepo

from .conftest import BASE, GUARD, HEAD, SLUG
from .fake_phase2 import (
    ACCEPTANCE_PATH,
    ACCEPTANCE_SOURCE,
    GROUP,
    GUARD_PATH,
    GUARD_SOURCE,
    GUARD_YML,
    PARENT,
    acceptance,
)


def _repo(source):
    return OracleRepo(SLUG, GUARD, protected_source=source)


async def _decide(api, source):
    return await decide(api, _repo(source), 5, await api.get_pr(5))


async def test_decide_returns_not_applicable_when_no_changed_file_is_protected(
    fake2, api2
):
    fake2.changed = [{"filename": "README.md"}, {"filename": "src/app.py"}]
    result = await _decide(api2, ACCEPTANCE_SOURCE)
    assert result.not_applicable


async def test_decide_returns_protected_when_a_changed_file_is_protected(fake2, api2):
    fake2.changed = [{"filename": "README.md"}, {"filename": "tests/acceptance/a.py"}]
    result = await _decide(api2, ACCEPTANCE_SOURCE)
    assert not result.not_applicable
    assert "tests/acceptance/a.py" in result.reason


async def test_decide_returns_protected_when_rename_leaves_a_protected_path(
    fake2, api2
):
    fake2.changed = [
        {"filename": "docs/a.py", "previous_filename": "tests/acceptance/a.py"}
    ]
    assert not (await _decide(api2, ACCEPTANCE_SOURCE)).not_applicable


async def test_decide_returns_protected_when_guard_input_dir_is_touched(fake2, api2):
    fake2.changed = [{"filename": "tests/acceptance/oracle/MANIFEST.sha256"}]
    assert not (await _decide(api2, GUARD_SOURCE)).not_applicable


async def test_decide_returns_not_applicable_when_guard_inputs_are_untouched(
    fake2, api2
):
    assert (await _decide(api2, GUARD_SOURCE)).not_applicable


async def test_decide_returns_protected_when_no_source_is_configured(fake2, api2):
    result = await _decide(api2, None)
    assert not result.not_applicable
    assert "no protected_source" in result.reason


@pytest.mark.parametrize("path", [ACCEPTANCE_PATH, GUARD_PATH])
async def test_decide_fails_closed_when_source_file_is_missing_at_base(
    fake2, api2, path
):
    fake2.files.pop((BASE, path))
    source = ACCEPTANCE_SOURCE if path == ACCEPTANCE_PATH else GUARD_SOURCE
    result = await _decide(api2, source)
    assert not result.not_applicable
    assert "missing at the base commit" in result.reason


@pytest.mark.parametrize(
    "text",
    [
        "protected:\n  paths: [a]\n",
        "just: text\n",
        "protected:\n  paths:\n",
        acceptance().replace("specs/*.feature", "${{ vars.SPECS }}"),
    ],
)
async def test_decide_fails_closed_when_acceptance_yml_is_bad_or_empty(
    fake2, api2, text
):
    fake2.files[(BASE, ACCEPTANCE_PATH)] = text
    assert not (await _decide(api2, ACCEPTANCE_SOURCE)).not_applicable


async def test_decide_fails_closed_when_guard_workflow_has_no_such_inputs(fake2, api2):
    fake2.files[(BASE, GUARD_PATH)] = GUARD_YML.replace("oracle-path", "other-path")
    assert not (await _decide(api2, GUARD_SOURCE)).not_applicable


async def test_decide_reads_base_not_head_when_head_widens_the_list(fake2, api2):
    fake2.files[(BASE, ACCEPTANCE_PATH)] = acceptance(protected="only/here")
    fake2.files[(HEAD, ACCEPTANCE_PATH)] = acceptance(protected="'**'")
    fake2.changed = [{"filename": "README.md"}]
    assert (await _decide(api2, ACCEPTANCE_SOURCE)).not_applicable
    assert set(fake2.content_refs) == {BASE}


async def test_decide_reads_base_not_head_when_head_narrows_the_list(fake2, api2):
    fake2.files[(HEAD, ACCEPTANCE_PATH)] = acceptance(protected="only/here")
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    assert not (await _decide(api2, ACCEPTANCE_SOURCE)).not_applicable
    assert set(fake2.content_refs) == {BASE}


@pytest.mark.parametrize(
    "path", ["specs/a.feature", "glue/test_x.py", "derivs/1.yaml", "Specs/A.FEATURE"]
)
async def test_decide_returns_protected_when_spec_glue_or_derivation_path_changed(
    fake2, api2, path
):
    fake2.files[(BASE, ACCEPTANCE_PATH)] = acceptance()
    fake2.changed = [{"filename": path}]
    assert not (await _decide(api2, ACCEPTANCE_SOURCE)).not_applicable


async def test_decide_returns_protected_when_pr_base_is_not_the_integration_branch(
    fake2, api2
):
    fake2.files[(BASE, ACCEPTANCE_PATH)] = acceptance(branch="development")
    result = await _decide(api2, ACCEPTANCE_SOURCE)
    assert not result.not_applicable
    assert "integration branch" in result.reason


async def test_decide_for_group_returns_not_applicable_when_group_diff_is_clean(
    fake2, api2
):
    pr = await api2.get_pr(5)
    repo = _repo(ACCEPTANCE_SOURCE)
    result = await decide(api2, repo, 5, pr, group_sha=GROUP)
    assert result.not_applicable
    assert fake2.compares == [f"{PARENT}...{GROUP}"]


async def test_decide_for_group_returns_blocked_when_other_pr_touches_protected(
    fake2, api2
):
    fake2.group_files = [
        {"filename": "README.md"},
        {"filename": "tests/acceptance/x.py"},
    ]
    result = await decide(
        api2, _repo(ACCEPTANCE_SOURCE), 5, await api2.get_pr(5), group_sha=GROUP
    )
    assert not result.not_applicable
    assert result.blocked
    assert "queue group changes protected path" in result.reason


async def test_decide_for_group_returns_blocked_when_sibling_is_batched_with_protected_pr(
    fake2, api2
):
    fake2.changed = [{"filename": "tests/acceptance/own.py"}]
    fake2.group_files = [
        {"filename": "tests/acceptance/own.py"},
        {"filename": "tests/acceptance/sibling.py"},
    ]
    result = await decide(
        api2, _repo(ACCEPTANCE_SOURCE), 5, await api2.get_pr(5), group_sha=GROUP
    )
    assert result.blocked
    assert "sibling.py" in result.reason


async def test_decide_for_group_returns_protected_unblocked_when_only_own_paths_are_protected(
    fake2, api2
):
    fake2.changed = [{"filename": "tests/acceptance/own.py"}]
    fake2.group_files = [{"filename": "tests/acceptance/own.py"}]
    result = await decide(
        api2, _repo(ACCEPTANCE_SOURCE), 5, await api2.get_pr(5), group_sha=GROUP
    )
    assert (result.not_applicable, result.blocked) == (False, False)


async def test_decide_returns_protected_when_pr_lists_more_files_than_the_api_cap(
    fake2, api2
):
    fake2.changed = [{"filename": f"src/f{i}.py"} for i in range(3000)]
    result = await _decide(api2, ACCEPTANCE_SOURCE)
    assert (result.not_applicable, result.blocked) == (False, False)
    assert "too many changed files" in result.reason


@pytest.mark.parametrize("status", ["diverged", "behind", "identical"])
async def test_decide_for_group_returns_protected_when_compare_status_is_unexpected(
    fake2, api2, status
):
    fake2.compare_status = status
    result = await decide(
        api2, _repo(ACCEPTANCE_SOURCE), 5, await api2.get_pr(5), group_sha=GROUP
    )
    assert not result.not_applicable


async def test_decide_for_group_returns_protected_when_compare_reaches_300_files(
    fake2, api2
):
    fake2.group_files = [{"filename": f"src/f{i}.py"} for i in range(300)]
    result = await decide(
        api2, _repo(ACCEPTANCE_SOURCE), 5, await api2.get_pr(5), group_sha=GROUP
    )
    assert not result.not_applicable
    assert "truncated" in result.reason
