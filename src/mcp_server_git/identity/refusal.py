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
GATED_REPO_MERGE_REFUSED = "GATED_REPO_MERGE_REFUSED"
PROTECTED_PATH_REFUSED = "PROTECTED_PATH_REFUSED"
PROTECTED_BRANCH_PUSH_REFUSED = "PROTECTED_BRANCH_PUSH_REFUSED"
GATE_LOCK_TIMEOUT = "GATE_LOCK_TIMEOUT"
GATE_LOCK_UNAVAILABLE = "GATE_LOCK_UNAVAILABLE"
DETECTED_GATE_UNREADABLE = "DETECTED_GATE_UNREADABLE"
MIXED_HOST_REFUSED = "MIXED_HOST_REFUSED"

__all__ = [
    "MIXED_HOST_REFUSED",
    "DETECTED_GATE_UNREADABLE",
    "GATED_REPO_MERGE_REFUSED",
    "GATE_LOCK_TIMEOUT",
    "GATE_LOCK_UNAVAILABLE",
    "IDENTITY_UNAVAILABLE",
    "NO_AGENT_IDENTITY",
    "OWNER_CREDENTIAL_REJECTED",
    "OWNER_OPERATION_REFUSED",
    "PROTECTED_BRANCH_PUSH_REFUSED",
    "PROTECTED_PATH_REFUSED",
    "IdentityRefused",
    "RefusalFailure",
    "unavailable",
]


class RefusalFailure(ToolFailure):
    """A ``ToolFailure`` that remembers its :class:`IdentityRefused`.

    Nested tool calls that receive one re-raise ``refusal`` so the outer
    ``@github_tool`` returns the typed refusal unchanged instead of text.
    """

    refusal: "IdentityRefused"

    def __new__(cls, text: str, refusal: "IdentityRefused") -> "RefusalFailure":
        obj = super().__new__(cls, text)
        obj.refusal = refusal
        return obj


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
        return RefusalFailure(str(self), self)


def unavailable(exc: Exception, target: str | None = None) -> IdentityRefused:
    """``IDENTITY_UNAVAILABLE`` for an :class:`IdentityError` (no secrets)."""
    return IdentityRefused(
        IDENTITY_UNAVAILABLE, target, None, f"{exc}. Fix the identity map or env file."
    )
