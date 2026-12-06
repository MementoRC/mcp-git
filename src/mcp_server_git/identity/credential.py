"""The credential the broker hands out (issue #362). Its repr never shows the token."""

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

__all__ = ["Credential", "fingerprint_of"]


def fingerprint_of(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Credential:
    """A resolved token plus the identity it belongs to."""

    token: str = field(repr=False)
    identity: str
    fingerprint: str
    expires_at: datetime | None = None

    @classmethod
    def for_token(
        cls, token: str, identity: str, expires_at: datetime | None = None
    ) -> "Credential":
        return cls(token, identity, fingerprint_of(token), expires_at)

    def __repr__(self) -> str:
        return (
            f"Credential(identity={self.identity!r}, "
            f"fingerprint={self.fingerprint[:12]!r}, token=<redacted>)"
        )

    __str__ = __repr__
