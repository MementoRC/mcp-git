"""Token redaction in errors, logs and offloaded results (#362, invariant 9).

Real handlers, files and interface wiring; no boundary mocks beyond the three
constructor services of ``GitLeanInterface``.
"""

import io
import logging
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mcp_server_git.identity.refusal import IdentityRefused
from mcp_server_git.lean.interface import GitLeanInterface, ToolDefinition
from mcp_server_git.lean.response_offloader import ResponseOffloader
from mcp_server_git.lean.token_limiter import MCPTokenLimiter
from mcp_server_git.utils.redact import (
    REDACTED,
    RedactingFilter,
    install_log_redaction,
    redact,
    redact_value,
)
from mcp_server_git.utils.tool_failure import ToolFailure, fail

SECRETS = {
    "ghp": "ghp_" + "a1B2" * 9,
    "github_pat": "github_pat_11ABCDEFG0" + "x_Y9" * 10,
    "ghs": "ghs_" + "c3D4" * 9,
    "gho": "gho_" + "e5F6" * 9,
    "ghu": "ghu_" + "g7H8" * 9,
}
URL_SECRET = "s3cr3tPassw0rd"
URL = f"https://x-access-token:{URL_SECRET}@github.com/acme/pilot.git"
SAMPLES = [*SECRETS.values(), URL_SECRET]


def _leaks(text: str) -> list[str]:
    return [s for s in SAMPLES if s in text]


@pytest.mark.parametrize("kind", list(SECRETS))
def test_redact_masks_token_when_prefix_matches(kind: str) -> None:
    text = f"fatal: auth failed for {SECRETS[kind]} on push"

    assert redact(text) == f"fatal: auth failed for {REDACTED} on push"


def test_redact_masks_url_password_when_x_access_token_url() -> None:
    result = redact(f"remote: {URL} rejected")

    assert URL_SECRET not in result
    assert "https://x-access-token:" in result
    assert "@github.com/acme/pilot.git rejected" in result


def test_redact_returns_text_unchanged_when_no_token_present() -> None:
    text = "pushed main to origin (ghost_town, github_page)"

    assert redact(text) == text


def test_redact_value_masks_nested_strings_when_structure_given() -> None:
    value = {"a": [SECRETS["ghp"], {"b": URL}], "n": 3}

    assert _leaks(str(redact_value(value))) == []
    assert redact_value(value)["n"] == 3


@pytest.mark.parametrize("kind", [*SECRETS, "url"])
def test_fail_masks_token_when_message_contains_secret(kind: str) -> None:
    secret = URL if kind == "url" else SECRETS[kind]

    result = fail(f"❌ Push failed: {secret}")

    assert isinstance(result, ToolFailure)
    assert _leaks(result) == []


def test_refusal_failure_carries_no_token_when_target_given() -> None:
    refusal = IdentityRefused("NO_AGENT_IDENTITY", "acme/pilot", None, "map it")

    assert _leaks(refusal.as_failure()) == []


@pytest.fixture
def root_log() -> Iterator[io.StringIO]:
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    root = logging.getLogger()
    root.addHandler(handler)
    yield buffer
    root.removeHandler(handler)


@pytest.mark.parametrize("secret", [*SECRETS.values(), URL])
def test_install_log_redaction_masks_record_when_secret_logged(
    root_log: io.StringIO, secret: str
) -> None:
    install_log_redaction()

    logging.getLogger("redaction.test").warning("push to %s failed", secret)
    logging.getLogger("redaction.test").warning(f"fstring {secret}")

    assert _leaks(root_log.getvalue()) == []
    assert root_log.getvalue().count(REDACTED) == 2


def test_install_log_redaction_masks_traceback_when_exception_logged(
    root_log: io.StringIO,
) -> None:
    install_log_redaction()

    try:
        raise RuntimeError(f"clone failed: {URL} {SECRETS['ghp']}")
    except RuntimeError:
        logging.getLogger("redaction.test").exception("boom")

    assert _leaks(root_log.getvalue()) == []
    assert "Traceback" in root_log.getvalue()


def test_install_log_redaction_adds_one_filter_when_called_twice(
    root_log: io.StringIO,
) -> None:
    install_log_redaction()
    install_log_redaction()

    handlers = [h for h in logging.getLogger().handlers if h.filters]
    assert all(
        sum(isinstance(f, RedactingFilter) for f in h.filters) == 1 for h in handlers
    )


@pytest.mark.parametrize("payload_kind", ["str", "dict"])
def test_offload_writes_masked_file_when_result_has_secrets(
    tmp_path: Path, payload_kind: str
) -> None:
    text = " ".join([*SECRETS.values(), URL])
    result = text if payload_kind == "str" else {"log": text}
    offloader = ResponseOffloader(MCPTokenLimiter(), offload_dir=str(tmp_path))

    offloaded = offloader.offload(result, "github_get_job_logs")

    written = Path(offloaded["full_output_path"]).read_text()
    assert _leaks(written) == []
    assert _leaks(offloaded["summary"]) == []
    assert REDACTED in written


def _failing_interface(message: str) -> GitLeanInterface:
    iface = GitLeanInterface(MagicMock(), MagicMock(), MagicMock())

    def boom() -> dict:
        raise RuntimeError(message)

    iface.register_tool(
        ToolDefinition(
            name="boom",
            implementation=boom,
            description="raises",
            schema={"type": "object"},
            domain="test",
            complexity="focused",
        )
    )
    return iface


@pytest.mark.parametrize("secret", [*SECRETS.values(), URL])
async def test_execute_tool_direct_masks_error_when_tool_raises_with_secret(
    secret: str,
) -> None:
    iface = _failing_interface(f"clone failed: {secret}")

    result = await iface.execute_tool_direct("boom", {})

    assert result["status"] == "error"
    assert _leaks(str(result)) == []
