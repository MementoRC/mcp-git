"""Pin ``git`` to an absolute path from the server's own PATH (#388 review).

The hook PATH (repo env bins, ``.venv/bin``, ``MCP_GIT_HOOK_PATH``) is handed to
git so its hooks find their tools. A child spawned with a bare ``git`` would be
looked up on that PATH too, so a repo-controlled ``git`` would run as the
server's git and bypass the agent gate. Every git child is therefore launched
by the absolute path found on the server's original PATH.
"""

import os
import shutil
from collections.abc import Sequence
from typing import Any

from ..utils.git_import import git as _gitpython

__all__ = ["git_executable", "pin_git_argv"]


def _configured() -> str:
    exe = getattr(getattr(_gitpython, "Git", None), "GIT_PYTHON_GIT_EXECUTABLE", None)
    return exe if isinstance(exe, str) and exe else "git"


def git_executable() -> str:
    """Absolute git path, resolved from ``os.environ['PATH']`` at call time.

    Raises ``FileNotFoundError`` when git is not on the server's PATH, so the
    caller never falls back to a lookup on the (repo-influenced) hook PATH.
    """
    exe = _configured()
    if os.path.isabs(exe):
        return exe
    found = shutil.which(exe, path=os.environ.get("PATH") or os.defpath)
    if found is None:
        raise FileNotFoundError(f"{exe!r} not found on the server PATH")
    return os.path.abspath(found)


def pin_git_argv(command: Any) -> Any:
    """*command* with a bare leading ``git`` replaced by :func:`git_executable`."""
    if not isinstance(command, Sequence) or isinstance(command, str) or not command:
        return command
    if command[0] != _configured() or os.path.isabs(str(command[0])):
        return command
    return [git_executable(), *command[1:]]
