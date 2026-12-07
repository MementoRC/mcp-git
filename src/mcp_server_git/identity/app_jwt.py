"""GitHub App JWT signing (issue #362, PR 3). The JWT is a secret: never log it."""

import time

import jwt

__all__ = ["build_app_jwt"]

_BACKDATE_S = 60  # tolerate clock drift between us and GitHub
_LIFETIME_S = 540  # GitHub caps an App JWT at 10 minutes


def build_app_jwt(app_id: int, private_key: str, now: float | None = None) -> str:
    """RS256 JWT with ``iat`` = now-60s, ``exp`` = now+9min, ``iss`` = *app_id*."""
    issued = int(time.time() if now is None else now)
    claims = {
        "iat": issued - _BACKDATE_S,
        "exp": issued + _LIFETIME_S,
        "iss": str(app_id),
    }
    return jwt.encode(claims, private_key, algorithm="RS256")
