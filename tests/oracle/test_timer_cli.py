"""The timer pass, the CLI and the systemd units (#398 phase 2)."""

import asyncio
import configparser
import tomllib
from pathlib import Path

import pytest

from mcp_server_git.oracle.cli import main
from mcp_server_git.oracle.config import CONFIG_ENV_VAR, OracleConfig, OracleRepo
from mcp_server_git.oracle.timer import run_once

from .conftest import GUARD, TOKEN
from .fake_phase2 import ACCEPTANCE_SOURCE, config_for

ROOT = Path(__file__).resolve().parents[2]
JWT = "JWTSECRET.payload.signature"


async def _mint(*_):
    return TOKEN


def _two_repos(base: OracleConfig) -> OracleConfig:
    repos = tuple(
        OracleRepo(slug, GUARD, protected_source=ACCEPTANCE_SOURCE)
        for slug in ("acme/widgets", "acme/broken")
    )
    return OracleConfig(base.app_id, base.private_key_file, repos, base.installation_id)


async def test_run_once_makes_no_posts_when_dry_run(fake2, oracle_config):
    fake2.reviews = []
    config = config_for(oracle_config, ACCEPTANCE_SOURCE)
    lines = await run_once(config, dry_run=True, mint=_mint)
    assert [(ln.result, ln.decision) for ln in lines] == [("dry_run", "not_applicable")]
    assert fake2.posts == []


async def test_run_once_continues_when_one_repo_fails(fake2, oracle_config):
    fake2.reviews = []
    fake2.failing_repos = {"broken"}
    lines = await run_once(_two_repos(oracle_config), mint=_mint)
    by_repo = {ln.repo: ln for ln in lines}
    assert by_repo["acme/broken"].is_error
    assert by_repo["acme/widgets"].result == "posted"


async def test_run_once_continues_when_the_token_mint_fails_for_one_repo(
    fake2, oracle_config
):
    fake2.reviews = []

    async def mint(_config, _owner, name):
        if name == "broken":
            raise RuntimeError("boom")
        return TOKEN

    lines = await run_once(_two_repos(oracle_config), mint=mint)
    by_repo = {ln.repo: ln for ln in lines}
    assert by_repo["acme/broken"].detail == "RuntimeError"
    assert by_repo["acme/widgets"].result == "posted"


async def test_run_once_continues_with_later_prs_when_one_pr_raises_unexpectedly(
    fake2, oracle_config, monkeypatch
):
    from mcp_server_git.oracle import timer

    real = timer.decide

    async def flaky(api, repo, number, pr, **kwargs):
        if number == 5:
            raise KeyError("secret-detail")
        return await real(api, repo, number, pr, **kwargs)

    monkeypatch.setattr(timer, "decide", flaky)
    fake2.reviews = []
    fake2.open_prs = [5, 6]
    lines = await run_once(config_for(oracle_config, ACCEPTANCE_SOURCE), mint=_mint)
    by_pr = {ln.pr: ln for ln in lines}
    assert (by_pr[5].is_error, by_pr[5].detail) == (True, "KeyError")
    assert by_pr[6].decision == "not_applicable"


async def test_run_once_returns_only_the_named_repo_when_filtered(fake2, oracle_config):
    fake2.reviews = []
    lines = await run_once(
        _two_repos(oracle_config), only=["ACME/widgets"], dry_run=True, mint=_mint
    )
    assert {ln.repo for ln in lines} == {"acme/widgets"}


async def test_run_once_reports_error_when_filtered_repo_is_not_configured(
    fake2, oracle_config
):
    lines = await run_once(
        config_for(oracle_config, None), only=["acme/other"], mint=_mint
    )
    assert [(ln.repo, ln.is_error) for ln in lines] == [("acme/other", True)]


async def test_run_once_reports_not_ready_without_error_when_owner_has_not_approved(
    fake2, oracle_config
):
    fake2.reviews = []
    lines = await run_once(config_for(oracle_config, None), mint=_mint)
    assert [ln.result for ln in lines] == ["not_ready"]
    assert fake2.check_posts == []


@pytest.fixture
def cli_env(tmp_path, key_file, monkeypatch):
    cfg = tmp_path / "oracle.toml"
    cfg.write_text(
        f'app_id = 1\nprivate_key_file = "{key_file}"\ninstallation_id = 99\n'
        f'[[repos]]\nslug = "acme/widgets"\nguard_workflow = "{GUARD}"\n'
        'protected_source = { kind = "acceptance_yml" }\n'
    )
    monkeypatch.setenv(CONFIG_ENV_VAR, str(cfg))
    monkeypatch.setattr("mcp_server_git.oracle.token.build_app_jwt", lambda *_: JWT)


async def test_main_prints_one_line_per_pr_and_returns_0_when_dry_run(
    fake2, cli_env, capsys
):
    fake2.reviews = []
    code = await asyncio.to_thread(main, ["run-once", "--dry-run"])
    out = capsys.readouterr().out.strip().splitlines()
    assert code == 0
    assert len(out) == 1
    assert out[0].startswith("repo=acme/widgets pr=5 kind=pr ")
    assert "result=dry_run" in out[0]
    assert fake2.posts == []
    assert JWT not in out[0] and TOKEN not in out[0]


async def test_main_returns_0_when_prs_are_only_not_ready(fake2, cli_env, capsys):
    fake2.reviews = []
    fake2.changed = [{"filename": "tests/acceptance/a.py"}]
    code = await asyncio.to_thread(main, ["run-once"])
    assert code == 0
    assert "result=not_ready" in capsys.readouterr().out


async def test_main_returns_1_when_a_repo_errors(fake2, cli_env, capsys):
    fake2.failing_repos = {"widgets"}
    code = await asyncio.to_thread(main, ["run-once"])
    assert code == 1
    assert "result=error" in capsys.readouterr().out


async def test_main_returns_1_when_config_is_missing(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(CONFIG_ENV_VAR, str(tmp_path / "absent.toml"))
    assert await asyncio.to_thread(main, ["run-once"]) == 1
    assert "config error" in capsys.readouterr().out


def _unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string((ROOT / name).read_text())
    return parser


def test_service_unit_parses_as_oneshot_when_run_through_pixi():
    unit = _unit("mcp-git-oracle.service")
    assert set(unit.sections()) == {"Unit", "Service"}
    assert unit["Service"]["Type"] == "oneshot"
    assert unit["Service"]["ExecStart"] == "%h/.pixi/bin/pixi run oracle-run-once"
    assert unit["Service"]["WorkingDirectory"].startswith("%h/")


def test_timer_unit_parses_with_schedule_keys_when_installed_to_timers_target():
    unit = _unit("mcp-git-oracle.timer")
    assert set(unit.sections()) == {"Unit", "Timer", "Install"}
    assert dict(unit["Timer"]) == {
        "OnBootSec": "2min",
        "OnUnitActiveSec": "5min",
        "Unit": "mcp-git-oracle.service",
    }
    assert unit["Install"]["WantedBy"] == "timers.target"


def test_pyproject_wires_console_script_and_pixi_task_when_unit_runs_the_cli():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert (
        data["project"]["scripts"]["mcp-git-oracle"] == "mcp_server_git.oracle.cli:main"
    )
    task = data["tool"]["pixi"]["tasks"]["oracle-run-once"]["cmd"]
    assert task.endswith("mcp_server_git.oracle.cli run-once")
