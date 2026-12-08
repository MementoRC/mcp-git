"""Typed identity refusals (issue #362).

An :class:`IdentityRefused` carries ``code``, ``target``, ``identity`` and
``hint``. It never carries a secret. Tools surface it as a ``ToolFailure``
via :meth:`IdentityRefused.as_failure`.
"""

from ..utils.tool_failure import ToolFailure

NO_AGENT_IDENTITY = "NO_AGENT_IDENTITY"
IDENTITY_UNAVAILABLE = "IDENTITY_UNAVAILABLE"
OWNER_CREDENTIAL_REJECTED = "OWNER_CREDENTIAL_REJECTED"
OWNER_OPERATION_REFUSED = "OWNER_OPERATION_REFUSED"

__all__ = [
    "IDENTITY_UNAVAILABLE",
    "NO_AGENT_IDENTITY",
    "OWNER_CREDENTIAL_REJECTED",
    "OWNER_OPERATION_REFUSED",
    "IdentityRefused",
    "unavailable",
]


class IdentityRefused(Exception):
    """The gate refused to hand out a credential."""

    def __init__(
        self,
        code: str,
        target: str | None,
        identity: str | None,
        hint: str,
    ) -> None:
        self.code = code
        self.target = target
        self.identity = identity
        self.hint = hint
        super().__init__(self._message())

    def _message(self) -> str:
        parts = [self.code]
        if self.target:
            parts.append(f"target={self.target}")
        if self.identity:
            parts.append(f"identity={self.identity}")
        return f"{' '.join(parts)}: {self.hint}"

    def as_failure(self) -> ToolFailure:
        return ToolFailure(str(self))


def unavailable(exc: Exception, target: str | None = None) -> IdentityRefused:
    """``IDENTITY_UNAVAILABLE`` for an :class:`IdentityError` (no secrets)."""
    return IdentityRefused(
        IDENTITY_UNAVAILABLE, target, None, f"{exc}. Fix the identity map or env file."
    )
