"""evict_token is safe against concurrent cache mutation (#372 item 4 review)."""

import threading
from datetime import UTC, datetime, timedelta

from mcp_server_git.identity import app_tokens
from mcp_server_git.identity.credential import Credential


def test_evict_token_never_raises_when_cache_is_mutated_from_other_threads():
    app_tokens.reset_app_caches()
    expires = datetime.now(UTC) + timedelta(hours=1)
    cred = Credential.for_token("ghs_" + "a" * 36, "app-bot", expires)
    errors: list[BaseException] = []
    stop = threading.Event()

    def churn() -> None:
        i = 0
        while not stop.is_set():
            with app_tokens._tokens_lock:
                app_tokens._tokens[("app-bot", 1, 2, str(i % 500))] = cred
            i += 1

    def evict() -> None:
        try:
            for _ in range(300):
                app_tokens.evict_token(cred.fingerprint)
        except BaseException as exc:  # noqa: BLE001 - the assertion reports it
            errors.append(exc)

    writer = threading.Thread(target=churn)
    writer.start()
    try:
        evict()
    finally:
        stop.set()
        writer.join()
        app_tokens.reset_app_caches()

    assert errors == []
