"""Per-call credential grant for a network git call (#362, PR 1b).

``transport_env(auth)`` yields the GitPython ``env=`` kwarg that points the
git child at the credential server: socket path and a nonce bound to *auth*'s
identity and repos, revoked when the call ends. No token is ever put there.

Stage-1 limitation (accepted): repo-owned hooks that git runs during the call
(``pre-push``, ``reference-transaction``, ...) inherit the socket and nonce env
vars and could ask the server for the granted credential while the call runs.
It cannot be scoped out cleanly: the credential helper is a child of the same
git process and needs the same env, and git offers no per-child env filter.
Disabling hooks (``core.hooksPath``) would silently skip the repo's quality
gates. The nonce is single-call and bound to the granted repos, and hooks are
repo-controlled code; stage 2 (OS-level isolation) closes this.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from ..identity.credential_server import credential_grant

if TYPE_CHECKING:
    from ._push_auth import PushAuth

__all__ = ["transport_env"]


@contextmanager
def transport_env(auth: "PushAuth | None") -> Iterator[dict[str, dict[str, str]]]:
    """``{"env": {...}}`` for GitPython while the call runs (empty without auth)."""
    if auth is None:
        yield {}
        return
    with credential_grant(auth.credential_identity, auth.targets) as env:
        yield {"env": env}
