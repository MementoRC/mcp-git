"""protected_source parsing in oracle.toml (#398 phase 2)."""

import pytest

from mcp_server_git.oracle.config import OracleConfigError, load_config

from .test_config import _write

ACCEPTANCE = (
    'protected_source = { kind = "acceptance_yml", path = ".acceptance.yml" }\n'
)
GUARD = (
    'protected_source = { kind = "guard_workflow_input", '
    'inputs = ["oracle-path", "manifest-path"] }\n'
)


def _repo(tmp_path, key_file, extra):
    return load_config(_write(tmp_path, key_file, extra)).repo("acme/widgets")


def test_load_config_returns_none_source_when_key_absent(tmp_path, key_file):
    assert _repo(tmp_path, key_file, "").protected_source is None


def test_load_config_returns_acceptance_source_when_kind_is_acceptance_yml(
    tmp_path, key_file
):
    source = _repo(tmp_path, key_file, ACCEPTANCE).protected_source
    assert (source.kind, source.path) == ("acceptance_yml", ".acceptance.yml")


def test_load_config_defaults_acceptance_path_when_path_absent(tmp_path, key_file):
    extra = 'protected_source = { kind = "acceptance_yml" }\n'
    assert _repo(tmp_path, key_file, extra).protected_source.path == ".acceptance.yml"


def test_load_config_points_guard_source_at_workflow_file_when_kind_is_guard_input(
    tmp_path, key_file
):
    source = _repo(tmp_path, key_file, GUARD).protected_source
    assert source.path == ".github/workflows/oracle-guard.yml"
    assert source.inputs == ("oracle-path", "manifest-path")


@pytest.mark.parametrize(
    "extra",
    [
        'protected_source = "x"\n',
        'protected_source = { kind = "other" }\n',
        "protected_source = { path = 'x' }\n",
        'protected_source = { kind = "acceptance_yml", inputs = ["a"] }\n',
        'protected_source = { kind = "guard_workflow_input" }\n',
        'protected_source = { kind = "guard_workflow_input", inputs = [] }\n',
        'protected_source = { kind = "guard_workflow_input", inputs = [1] }\n',
        'protected_source = { kind = "guard_workflow_input", inputs = ["a"], path = "x" }\n',
    ],
)
def test_load_config_raises_when_protected_source_is_malformed(
    tmp_path, key_file, extra
):
    with pytest.raises(OracleConfigError):
        _repo(tmp_path, key_file, extra)
