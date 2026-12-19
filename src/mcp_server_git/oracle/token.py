"""One-repo, minimal-permission installation token for the oracle App (#398).

Deliberately uncached: the shared App token cache is keyed without permissions,
so reusing it would hand back a broader token than the oracle needs.
"""

from ..identity.app_api import Ctx, lookup_installation, mint_token
from ..identity.app_jwt import build_app_jwt
from ..identity.config import IdentityError, read_private_key
from .config import OracleConfig, OracleConfigError

__all__ = ["ORACLE_PERMISSIONS", "IDENTITY", "mint_oracle_token"]

IDENTITY = "oracle"
ORACLE_PERMISSIONS = {
    "checks": "write",
    "pull_requests": "read",
    "contents": "read",
    "actions": "write",
    "administration": "read",
}


async def mint_oracle_token(config: OracleConfig, owner: str, repo: str) -> str:
    """Mint a token for *owner/repo* only, with :data:`ORACLE_PERMISSIONS`.

    Raises:
        IdentityRefused: lookup or mint failed (no body, JWT or token in the text).
    """
    ctx = Ctx(f"{owner}/{repo}", IDENTITY)
    try:
        key = read_private_key(IDENTITY, config.private_key_file)
    except IdentityError as exc:
        raise OracleConfigError(str(exc)) from None
    app_jwt = build_app_jwt(config.app_id, key)
    installation = config.installation_id or await lookup_installation(
        app_jwt, owner, repo, ctx
    )
    credential = await mint_token(
        app_jwt, installation, owner, ctx, repo, permissions=ORACLE_PERMISSIONS
    )
    return credential.token
