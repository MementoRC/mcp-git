"""Per-call nonces for the credential helper (#362, PR 1b).

A nonce is minted for one network git call, bound to the call's identity and
target repos, and revoked when the call ends (or after ``ttl`` seconds,
whichever is first). The helper request is answered only when the nonce is live
AND the requested host/path is one of the bound targets.
"""

import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

__all__ = ["DEFAULT_TTL_SECONDS", "NonceGrant", "NonceRegistry", "match_target"]

DEFAULT_TTL_SECONDS = 3600.0
_GITHUB_HOST = "github.com"


@dataclass(frozen=True)
class NonceGrant:
    """What a live nonce is allowed to fetch."""

    identity: str
    targets: tuple[str, ...]
    expires_at: float


class NonceRegistry:
    """Thread-safe live-nonce table with an injectable clock."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._grants: dict[str, NonceGrant] = {}
        # Fingerprints (never tokens) of the credentials served per nonce, so a
        # git 401 (credential erase) can evict exactly those from the App cache.
        self._served: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    def mint(self, identity: str, targets: Iterable[str]) -> str:
        nonce = secrets.token_urlsafe(32)
        grant = NonceGrant(identity, tuple(targets), self._clock() + self._ttl)
        with self._lock:
            self._grants[nonce] = grant
        return nonce

    def revoke(self, nonce: str) -> None:
        with self._lock:
            self._grants.pop(nonce, None)
            self._served.pop(nonce, None)

    def lookup(self, nonce: str) -> NonceGrant | None:
        """The grant for a live nonce; an expired one is dropped and not returned."""
        with self._lock:
            grant = self._grants.get(nonce)
            if grant is not None and grant.expires_at <= self._clock():
                del self._grants[nonce]
                self._served.pop(nonce, None)
                return None
            return grant

    def note_served(self, nonce: str, fingerprint: str) -> None:
        """Remember that a live *nonce* was served the credential *fingerprint*."""
        with self._lock:
            if nonce in self._grants:
                self._served.setdefault(nonce, set()).add(fingerprint)

    def take_served(self, nonce: str) -> tuple[str, ...]:
        """Fingerprints served to *nonce*, forgotten once returned."""
        with self._lock:
            return tuple(self._served.pop(nonce, ()))


def match_target(grant: NonceGrant, protocol: str, host: str, path: str) -> str | None:
    """The bound ``owner/repo`` the request names, or None when it is not bound.

    Accepts https + github.com only; the path may carry a ``.git`` suffix.
    """
    if protocol != "https" or host.lower() not in (_GITHUB_HOST, f"{_GITHUB_HOST}:443"):
        return None
    slug = path.strip("/").removesuffix(".git").casefold()
    return next((t for t in grant.targets if t.casefold() == slug), None)
