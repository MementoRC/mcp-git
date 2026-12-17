"""Resolve the PATH git hooks need (#388).

Hooks installed by pre-commit call tools (``pre-commit``) that live in the
repo's own env, which the server process PATH lacks. Nothing is executed here:
only already-installed env directories are used.
"""

import os
from collections.abc import Iterable
from pathlib import Path

from ..utils.tool_failure import ToolFailure
from .hook_failure import (
    is_missing_tool_failure,
    missing_tool_failure,
    missing_tool_output,
)

__all__ = [
    "HOOK_PATH_ENV",
    "HOOK_PIXI_ENV",
    "hook_env",
    "hook_missing_tool",
    "hook_path_env",
    "hook_path_prefixes",
    "is_missing_tool_failure",
    "main_worktree_root",
    "missing_tool_failure",
    "missing_tool_output",
    "repo_hook_prefixes",
]

HOOK_PATH_ENV = "MCP_GIT_HOOK_PATH"
HOOK_PIXI_ENV = "MCP_GIT_HOOK_PIXI_ENV"
_PIXI_ORDER = ("default", "dev", "quality")
_PYPROJECT_READ_LIMIT = 256 * 1024  # bytes; ``[tool.pixi`` sits near the top


def _is_pixi_managed(root: Path) -> bool:
    if (root / "pixi.toml").is_file():
        return True
    try:
        with (root / "pyproject.toml").open("rb") as handle:
            head = handle.read(_PYPROJECT_READ_LIMIT)
    except OSError:
        return False
    return b"[tool.pixi" in head


def _env_names(envs: Path) -> list[str]:
    """MCP_GIT_HOOK_PIXI_ENV (comma list) only, else default, dev, quality, rest."""
    configured = os.environ.get(HOOK_PIXI_ENV, "")
    names = [n.strip() for n in configured.split(",") if n.strip()]
    if names:
        return names
    try:
        others = sorted(p.name for p in envs.iterdir() if p.is_dir())
    except OSError:
        return []
    return [*_PIXI_ORDER, *others]


def _pixi_bins(root: Path) -> list[Path]:
    """Installed ``<root>/.pixi/envs/<env>/bin`` dirs, highest priority first."""
    envs = root / ".pixi" / "envs"
    bins = (envs / name / "bin" for name in _env_names(envs))
    return [b for b in dict.fromkeys(bins) if b.is_dir()]


def _roots(repo_root: Path, main_root: Path | None) -> list[Path]:
    roots = [repo_root]
    if main_root is not None and main_root != repo_root:
        roots.append(main_root)
    return roots


def _user_entries() -> list[str]:
    raw = os.environ.get(HOOK_PATH_ENV, "")
    return [
        entry
        for entry in raw.split(os.pathsep)
        if entry and os.path.isabs(entry) and os.path.isdir(entry)
    ]


def _dedupe(entries: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(entries))


def hook_path_prefixes(
    repo_root: str | Path, main_root: str | Path | None = None
) -> list[str]:
    """PATH entries to prepend for hooks, in order: ``MCP_GIT_HOOK_PATH``, repo
    pixi env bins, ``.venv/bin``, ``~/.pixi/bin``, ``~/.local/bin``."""
    root = Path(repo_root)
    roots = _roots(root, Path(main_root) if main_root else None)
    prefixes = _user_entries()
    # Linked worktree first, then the main worktree: its envs add to, rather
    # than replace, whatever the linked one has installed.
    for candidate in roots:
        if _is_pixi_managed(candidate):
            prefixes.extend(str(p) for p in _pixi_bins(candidate))
    for candidate in roots:
        venv_bin = candidate / ".venv" / "bin"
        if venv_bin.is_dir():
            prefixes.append(str(venv_bin))
    try:
        home = Path.home()
    except RuntimeError:
        return _dedupe(prefixes)
    for user_dir in (home / ".pixi" / "bin", home / ".local" / "bin"):
        if user_dir.is_dir():
            prefixes.append(str(user_dir))
    return _dedupe(prefixes)


def hook_env(
    repo_root: str | Path, main_root: str | Path | None = None
) -> dict[str, str]:
    """Copy of ``os.environ`` with the hook PATH prefixes in front of PATH."""
    return {**os.environ, **hook_path_env(hook_path_prefixes(repo_root, main_root))}


def main_worktree_root(root: str | Path) -> Path | None:
    """Main worktree root when *root* is a linked worktree (``.git`` is a file)."""
    base = Path(os.path.abspath(root))
    try:
        first = (base / ".git").read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError, UnicodeDecodeError):
        return None
    # A relative gitdir is relative to the worktree dir, not the process cwd.
    gitdir = Path(os.path.normpath(base / first.removeprefix("gitdir:").strip()))
    # <main>/.git/worktrees/<name>
    if len(gitdir.parents) > 2 and gitdir.parent.name == "worktrees":
        common = gitdir.parent.parent
        return common.parent if common.name == ".git" else None
    return None


def repo_hook_prefixes(working_dir: str | Path) -> list[str]:
    """Hook PATH prefixes for a repo working dir, with the main-worktree fallback."""
    return hook_path_prefixes(working_dir, main_worktree_root(working_dir))


def hook_path_env(prefixes: list[str], path: str | None = None) -> dict[str, str]:
    """``{"PATH": ...}`` with *prefixes* in front of *path* (default: the current
    PATH); ``{}`` if there are no prefixes."""
    if not prefixes:
        return {}
    original = os.environ.get("PATH", "") if path is None else path
    entries = [*prefixes, *(p for p in original.split(os.pathsep) if p)]
    return {"PATH": os.pathsep.join(_dedupe(entries))}


def hook_missing_tool(working_dir: str | Path, error_text: str) -> ToolFailure | None:
    """HOOK_ENV_MISSING_TOOL failure when a hook's *error_text* names a missing
    tool, else None (the caller renders its own failure)."""
    if not is_missing_tool_failure(error_text):
        return None
    return missing_tool_failure(error_text, repo_hook_prefixes(working_dir))
