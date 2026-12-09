"""Shared error boundary for public GitHub tools (issue #366).

``@github_tool("getting issue")`` turns an :class:`IdentityRefused` into its
typed ``ToolFailure`` unchanged and any other exception into a redacted
``❌ Error getting issue: <reason>`` failure, so tools carry no per-tool
``except Exception`` that could swallow a refusal.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from mcp_server_git.identity.refusal import IdentityRefused
from mcp_server_git.utils.redact import redact
from mcp_server_git.utils.tool_failure import fail

logger = logging.getLogger(__name__)

TOOL_MARKER = "__github_tool__"

__all__ = ["TOOL_MARKER", "github_tool"]


def github_tool(
    action: str,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Wrap an async GitHub tool; *action* completes ``❌ Error <action>: ...``."""

    def decorate(func: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await func(*args, **kwargs)
            except IdentityRefused as refusal:
                return refusal.as_failure()
            except Exception as e:
                reason = redact(str(e))
                # No exc_info: a traceback can carry the unredacted message.
                logger.error("Error %s: %s (%s)", action, reason, type(e).__name__)
                return fail(f"❌ Error {action}: {reason}")

        setattr(wrapper, TOOL_MARKER, True)
        return wrapper

    return decorate
