"""Wire constants shared by the credential server and the git helper (#362, PR 1b).

The helper is a child of git; the server places the socket path and the
per-call nonce in the git child env only. Neither is a secret on its own: the
nonce is useless outside its call and its bound repo.
"""

ENV_SOCKET = "MCP_GIT_CRED_SOCKET"
ENV_NONCE = "MCP_GIT_CRED_NONCE"
HELPER_MODULE = "mcp_server_git.identity.git_credential_helper"
MAX_LINE_BYTES = 8192
REPLY_TIMEOUT_SECONDS = 120.0

__all__ = [
    "ENV_NONCE",
    "ENV_SOCKET",
    "HELPER_MODULE",
    "MAX_LINE_BYTES",
    "REPLY_TIMEOUT_SECONDS",
]
