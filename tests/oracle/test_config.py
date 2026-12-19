"""Oracle config loading (#398): real files in tmp_path."""

import pytest

from mcp_server_git.oracle.config import (
    CONFIG_ENV_VAR,
    OracleConfigError,
    load_config,
)

TEXT = """
app_id = 6065931
private_key_file = "{key}"
installation_id = 42

[[repos]]
slug = "acme/widgets"
guard_workflow = "oracle-guard.yml"
"""


def _write(tmp_path, key_file, extra: str = ""):
    path = tmp_path / "oracle.toml"
    path.write_text(TEXT.format(key=key_file) + extra)
    return path


def test_load_config_returns_frozen_config_when_file_valid(tmp_path, key_file):
    config = load_config(_write(tmp_path, key_file))
    assert config.app_id == 6065931
    assert config.installation_id == 42
    assert config.repo("ACME/widgets").guard_workflow == "oracle-guard.yml"
    assert config.repo("acme/other") is None
    with pytest.raises(AttributeError):
        config.app_id = 1


def test_load_config_defaults_guard_event_when_key_absent(tmp_path, key_file):
    config = load_config(_write(tmp_path, key_file))
    assert config.repo("acme/widgets").guard_event == "pull_request_target"


def test_load_config_reads_guard_event_when_key_present(tmp_path, key_file):
    path = _write(tmp_path, key_file, 'guard_event = "pull_request"\n')
    assert load_config(path).repo("acme/widgets").guard_event == "pull_request"


def test_load_config_reads_env_path_when_no_path_given(tmp_path, key_file, monkeypatch):
    monkeypatch.setenv(CONFIG_ENV_VAR, str(_write(tmp_path, key_file)))
    assert load_config().app_id == 6065931


def test_load_config_raises_when_file_missing(tmp_path):
    with pytest.raises(OracleConfigError, match="not found"):
        load_config(tmp_path / "absent.toml")


def test_load_config_raises_when_top_level_key_unknown(tmp_path, key_file):
    path = _write(tmp_path, key_file)
    path.write_text("bogus = 1\n" + path.read_text())
    with pytest.raises(OracleConfigError, match="unknown key"):
        load_config(path)


def test_load_config_raises_when_repo_key_unknown(tmp_path, key_file):
    path = _write(tmp_path, key_file, 'extra = "x"\n')
    with pytest.raises(OracleConfigError, match="unknown key"):
        load_config(path)


def test_load_config_raises_when_key_file_world_readable(tmp_path, key_file):
    key_file.chmod(0o644)
    with pytest.raises(OracleConfigError, match="chmod 600"):
        load_config(_write(tmp_path, key_file))


def test_load_config_raises_when_key_file_is_symlink(tmp_path, key_file):
    link = tmp_path / "link.pem"
    link.symlink_to(key_file)
    with pytest.raises(OracleConfigError, match="missing or unreadable"):
        load_config(_write(tmp_path, link))


def test_load_config_raises_when_key_file_inside_git_worktree(tmp_path, key_file):
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    inside = checkout / "oracle.pem"
    inside.write_bytes(key_file.read_bytes())
    inside.chmod(0o600)
    with pytest.raises(OracleConfigError, match="outside agent-writable trees"):
        load_config(_write(tmp_path, inside))


def test_load_config_raises_when_key_file_missing(tmp_path):
    with pytest.raises(OracleConfigError, match="missing or unreadable"):
        load_config(_write(tmp_path, tmp_path / "nokey.pem"))


def test_load_config_raises_when_app_id_not_integer(tmp_path, key_file):
    path = _write(tmp_path, key_file)
    path.write_text(path.read_text().replace("6065931", '"6065931"'))
    with pytest.raises(OracleConfigError, match="app_id"):
        load_config(path)
