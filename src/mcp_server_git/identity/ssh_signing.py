"""Whether SSH_AUTH_SOCK may reach a signing child (#372 item 1).

The agent socket is only needed when the repo signs with ``gpg.format=ssh``.
Anything else (openpgp, x509, unset, unreadable) never needs it, so hooks
spawned by commit/tag/rebase do not get it. Fails closed on any error.
"""

import os
import subprocess
from pathlib import Path

from .env_policy import build_child_env

__all__ = ["ssh_signing_format"]

_TIMEOUT_SECONDS = 10


def ssh_signing_format(repo_path: str | os.PathLike[str] | None) -> bool:
    """True only if *repo_path*'s effective ``gpg.format`` is exactly ``ssh``."""
    if not repo_path or not Path(repo_path).is_dir():
        return False
    try:
        result = subprocess.run(
            ["git", "config", "--get", "gpg.format"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=build_child_env(signing=False),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "ssh"
