"""Tell a git hook that lacks a tool from a hook that rejected the change (#388).

Classification uses the hook's output only. git's own exit status says nothing
here: ``git commit`` returns 1 for a failed hook and a 127 from git is not a
hook signal.
"""

import os
import re

from ..utils.tool_failure import ToolFailure, fail

__all__ = [
    "is_missing_tool_failure",
    "missing_tool_failure",
    "missing_tool_output",
]

_PATH_DISPLAY_LIMIT = 2000

_MISSING_TOOL = re.compile(
    r"did you forget to activate"
    r"|command not found"  # bash: ``x: command not found``
    r"|: not found\b"  # dash/sh: ``hooks/pre-commit: 2: x: not found``
    r"|bad interpreter: no such file or directory"  # shebang names a missing tool
    r"|\benv: .{1,120}?: no such file or directory"  # ``#!/usr/bin/env tool``
    r"|\b(?:cannot|can't|failed to) (?:exec|execute|spawn|run)\b.*"
    r"no such file or directory",
    re.IGNORECASE,
)


def is_missing_tool_failure(output: str) -> bool:
    """True when a failed hook run's output looks like a missing tool."""
    return bool(_MISSING_TOOL.search(output))


def missing_tool_output(stderr: str, stdout: str = "") -> str:
    """*stderr* plus any *stdout* line that names the missing tool."""
    text = stderr.strip()
    extra = [
        line.strip()
        for line in stdout.splitlines()
        if _MISSING_TOOL.search(line) and line.strip() not in text
    ]
    return "\n".join([text, *extra]) if extra else text


def _effective_path(prefixes: list[str]) -> str:
    """The PATH the hooks ran with: *prefixes* in front of the current PATH,
    de-duplicated and capped at ``_PATH_DISPLAY_LIMIT`` characters."""
    original = os.environ.get("PATH", "")
    entries = [*prefixes, *(p for p in original.split(os.pathsep) if p)]
    path = os.pathsep.join(dict.fromkeys(entries)) or "(empty)"
    if len(path) > _PATH_DISPLAY_LIMIT:
        return path[:_PATH_DISPLAY_LIMIT] + "..."
    return path


def missing_tool_failure(output: str, prefixes: list[str]) -> ToolFailure:
    """``HOOK_ENV_MISSING_TOOL`` failure naming the PATH prefixes that were tried
    and the full effective PATH the hooks ran with."""
    tried = ", ".join(prefixes) if prefixes else "(none found)"
    return fail(
        "❌ HOOK_ENV_MISSING_TOOL: a git hook could not find a tool it needs "
        f"(not rejected by the hook's checks).\n{output}\n"
        f"PATH prefixes tried: {tried}\n"
        f"Effective PATH: {_effective_path(prefixes)}\n"
        "🪝 Set MCP_GIT_HOOK_PATH (os.pathsep-separated absolute dirs) or "
        "MCP_GIT_HOOK_PIXI_ENV for the server"
    )
