"""detected.toml that exists but cannot be loaded fails closed (#375 item 4)."""

import pytest

from mcp_server_git.identity.agent_gate import (
    DetectedGateError,
    detected_path,
    detected_repos,
    effective_gate,
    record_detected,
    reset_detected,
)
from mcp_server_git.identity.merge_gate import refuse_if_gated
from mcp_server_git.identity.refusal import DETECTED_GATE_UNREADABLE, IdentityRefused
from tests.test_gated_repo_merge import _config

GOOD = 'version = 1\n[repos."a/one"]\ndetected_at = "x"\n'
CORRUPT = [
    "version = 1\n[repos.",  # truncated mid-write
    "version = 2\n",
    "version = 1\nrepos = 3\n",
    'version = 1\n[repos."not a slug"]\ndetected_at = "x"\n',
    'version = 1\n[repos."a/one"]\nwhen = "x"\n',
    "\xff\xfe not toml",
    'version = true\n[repos."a/one"]\ndetected_at = "x"\n',  # True == 1 in Python
    'version = 1.0\n[repos."a/one"]\ndetected_at = "x"\n',  # 1.0 == 1 in Python
    'version = 1\nextra = 1\n[repos."a/one"]\ndetected_at = "x"\n',  # unknown top key
    'version = 1\n[repos."a/one"]\ndetected_at = "x"\nnote = "y"\n',  # unknown entry key
]


def _write(text: str) -> None:
    detected_path().parent.mkdir(parents=True, exist_ok=True)
    detected_path().write_bytes(text.encode("utf-8", "surrogateescape"))


@pytest.mark.parametrize("text", CORRUPT)
def test_detected_repos_raises_when_file_is_corrupt_and_no_set_is_in_memory(text):
    _write(text)
    with pytest.raises(DetectedGateError) as raised:
        detected_repos()
    assert str(detected_path()) in str(raised.value)


def test_detected_repos_raises_when_file_is_unreadable_and_no_set_is_in_memory():
    detected_path().mkdir(parents=True)  # a directory cannot be read as the file
    with pytest.raises(DetectedGateError):
        detected_repos()


def test_detected_repos_returns_empty_when_file_is_missing():
    assert detected_repos() == frozenset()


@pytest.mark.parametrize("text", ["", "\n  \n"])
def test_detected_repos_returns_empty_when_file_is_empty(text):
    _write(text)
    assert detected_repos() == frozenset()


@pytest.mark.parametrize("text", CORRUPT)
def test_detected_repos_keeps_set_when_file_turns_corrupt_after_a_good_load(text):
    _write(GOOD)
    assert detected_repos() == {"a/one"}
    _write(text)
    assert detected_repos() == {"a/one"}


def test_detected_repos_keeps_set_when_file_is_corrupt_after_record_detected():
    record_detected("a/one")
    _write("version = 1\n[repos.")
    assert detected_repos() == {"a/one"}


def test_detected_repos_recovers_when_corrupt_file_is_repaired():
    _write("version = 1\n[repos.")
    with pytest.raises(DetectedGateError):
        detected_repos()
    _write(GOOD)
    assert detected_repos() == {"a/one"}


def test_detected_repos_refuses_again_when_process_restarts_over_corrupt_file():
    _write(GOOD)
    assert detected_repos() == {"a/one"}
    _write("version = 1\n[repos.")
    reset_detected()  # a restart: the in-memory set is gone
    with pytest.raises(DetectedGateError):
        detected_repos()


def test_record_detected_keeps_corrupt_file_when_no_set_is_in_memory():
    corrupt = "version = 1\n[repos."
    _write(corrupt)
    record_detected("a/two")
    assert detected_path().read_text() == corrupt
    with pytest.raises(DetectedGateError):
        detected_repos()


def test_effective_gate_raises_when_detected_file_is_corrupt(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch)
    _write("version = 1\n[repos.")
    with pytest.raises(DetectedGateError, match="detected.toml"):
        effective_gate()


async def test_refuse_if_gated_refuses_with_code_and_file_when_detected_is_corrupt(
    tmp_path, monkeypatch
):
    _config(tmp_path, monkeypatch)
    _write("version = 1\n[repos.")
    with pytest.raises(IdentityRefused) as raised:
        await refuse_if_gated("acme/widget", None)
    assert raised.value.code == DETECTED_GATE_UNREADABLE
    assert str(detected_path()) in raised.value.hint
