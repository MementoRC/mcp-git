"""The credential server logs one INFO line per served grant, never a secret."""

import asyncio
import logging

import pytest

from mcp_server_git.identity.credential import Credential
from mcp_server_git.identity.credential_server import CredentialServer

TOKEN = "ghp_" + "s" * 36
LOGGER = "mcp_server_git.identity.credential_server"


async def _resolver(target: str | None) -> Credential:
    return Credential.for_token(TOKEN, "bot")


def _answer(server: CredentialServer, nonce: str, path: str) -> dict[str, object]:
    request = {
        "nonce": nonce,
        "protocol": "https",
        "host": "github.com",
        "path": path,
    }
    return asyncio.run(server.answer(request))


def test_answer_logs_one_info_line_without_secrets_when_grant_served(
    caplog: pytest.LogCaptureFixture,
) -> None:
    server = CredentialServer(resolver=_resolver)
    nonce = server.registry.mint("bot", ("acme/widget",))

    with caplog.at_level(logging.INFO, logger=LOGGER):
        reply = _answer(server, nonce, "acme/widget.git")

    assert reply == {"ok": True, "password": TOKEN}
    records = [r for r in caplog.records if r.name == LOGGER]
    assert [r.levelno for r in records] == [logging.INFO]
    assert records[0].getMessage() == (
        "credential grant served identity=bot target=acme/widget host=github.com"
    )
    assert TOKEN not in caplog.text
    assert nonce not in caplog.text


def test_answer_logs_warning_and_no_info_when_nonce_not_live(
    caplog: pytest.LogCaptureFixture,
) -> None:
    server = CredentialServer(resolver=_resolver)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        reply = _answer(server, "dead-nonce", "acme/widget.git")

    assert reply == {"ok": False, "error": "refused"}
    records = [r for r in caplog.records if r.name == LOGGER]
    assert [r.levelno for r in records] == [logging.WARNING]
    assert "dead-nonce" not in caplog.text


def test_logger_emits_info_when_root_level_is_warning() -> None:
    logger = logging.getLogger(LOGGER)

    assert logger.isEnabledFor(logging.INFO)
