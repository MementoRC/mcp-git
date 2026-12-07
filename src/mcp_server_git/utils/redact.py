"""Token redaction for errors, logs and offloaded results (issue #362, J).

Masks GitHub token text (``ghp_``, ``github_pat_``, ``ghs_``, ``gho_``, ``ghu_``, ``ghr_``) and the
password part of ``x-access-token:<...>@`` URLs. Kept free of package imports
so any layer, including ``utils.tool_failure``, can use it.
"""

import logging
import re
from typing import Any

__all__ = [
    "REDACTED",
    "RedactingFilter",
    "install_log_redaction",
    "redact",
    "redact_value",
]

REDACTED = "[REDACTED]"

_TOKEN_RE = re.compile(r"\b(?:github_pat|ghp|ghs|gho|ghu|ghr)_[A-Za-z0-9_]+")
_URL_CRED_RE = re.compile(r"(x-access-token:)[^@\s/]*@", re.IGNORECASE)
# GitHub App JWTs: base64url header ``eyJ...`` . payload . signature
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


def redact(text: str) -> str:
    """Return *text* with token patterns masked."""
    text = _URL_CRED_RE.sub(rf"\1{REDACTED}@", text)
    text = _JWT_RE.sub(REDACTED, text)
    return _TOKEN_RE.sub(REDACTED, text)


def redact_value(value: Any) -> Any:
    """Redact every string inside a str/dict/list/tuple structure."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(redact_value(v) for v in value)
    return value


class RedactingFilter(logging.Filter):
    """Handler filter that masks tokens in the rendered log message."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        if not record.exc_text and record.exc_info and record.exc_info[0]:
            # Render now so the handler's formatter reuses the redacted text.
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def install_log_redaction() -> None:
    """Attach :class:`RedactingFilter` to every root handler (once each)."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
