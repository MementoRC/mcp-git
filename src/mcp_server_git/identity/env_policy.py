"""Canonical credential-env lists, startup scrub and child-env builder (#362).

Strict mode only: the server removes ``SERVER_SCRUB`` from its own
``os.environ`` at startup, and every child process env is built by
``build_child_env``, which strips ``CHILD_STRIP``, inherited ``GIT_CONFIG_*``
and (except for signing subcommands) ``SSH_AUTH_SOCK``. Non-strict mode keeps
today's behaviour: no scrub, and the builder is a plain copy plus extras.
"""

import os
import re
from collections.abc import Mapping

from .policy import is_strict

__all__ = [
    "CHILD_STRIP",
    "SERVER_SCRUB",
    "SIGNING_SUBCOMMANDS",
    "build_child_env",
    "scrub_server_env",
]

SERVER_SCRUB: tuple[str, ...] = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
)

CHILD_STRIP: tuple[str, ...] = (
    *SERVER_SCRUB,
    "AZURE_DEVOPS_TOKEN",
    "GIT_ASKPASS",
    "SSH_ASKPASS",
)

# Subcommands that may create signed commits and so keep SSH_AUTH_SOCK.
SIGNING_SUBCOMMANDS = frozenset({"commit", "tag", "rebase", "merge", "cherry-pick"})

_SSH_AUTH_SOCK = "SSH_AUTH_SOCK"
_GIT_CONFIG_RE = re.compile(
    r"^GIT_CONFIG_(COUNT|PARAMETERS|KEY_\d+|VALUE_\d+)$", re.IGNORECASE
)


def scrub_server_env() -> list[str]:
    """Strict mode: drop ``SERVER_SCRUB`` from ``os.environ``; return removed names.

    Reads no values. Call after dotenv loading and ``init_policy()``.
    ``AZURE_DEVOPS_TOKEN`` and ``SSH_AUTH_SOCK`` stay.
    """
    if not is_strict():
        return []
    return [name for name in SERVER_SCRUB if os.environ.pop(name, None) is not None]


def build_child_env(
    base: Mapping[str, str] | None = None,
    *,
    signing: bool = False,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Env for a child process: *base* (default ``os.environ``) minus the strip lists.

    ``signing=True`` keeps ``SSH_AUTH_SOCK`` (commit/tag-style subcommands).
    *extra* is applied last, so callers can still set what they need.
    """
    env = dict(os.environ if base is None else base)
    if is_strict():
        drop = set(CHILD_STRIP)
        if not signing:
            drop.add(_SSH_AUTH_SOCK)
        env = {
            k: v
            for k, v in env.items()
            if k not in drop and not _GIT_CONFIG_RE.match(k)
        }
    if extra:
        env.update(extra)
    return env
