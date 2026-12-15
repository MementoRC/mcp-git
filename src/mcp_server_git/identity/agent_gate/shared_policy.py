"""``policy.toml``: the owner-written shared agent-gate policy (schema v1).

mcp-git only READS this file (reload keyed by inode, mtime and size) and never writes it::

    version = 1
    [gated]
    repos = ["owner/repo"]
    ruleset_names = ["oracle-ruleset"]
    [[protected]]
    repo = "owner/repo"
    mode = "deny"          # or "flag"
    paths = [".github/workflows/**", "CODEOWNERS"]

A missing file means no shared rules. Anything else wrong (parse error, unknown
key, wrong type, bad glob) raises :class:`AgentGatePolicyError`; callers fail
closed instead of ignoring the file.
"""

import re
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import IdentityError
from .globs import compile_glob, normalize_policy_glob
from .paths import policy_path

__all__ = [
    "MODES",
    "AgentGatePolicyError",
    "ProtectedRule",
    "SharedPolicy",
    "reset_shared_policy",
    "shared_policy",
]

MODES = ("deny", "flag")
_SLUG = re.compile(r"^[^/\s]+/[^/\s]+$")


class AgentGatePolicyError(IdentityError):
    """``policy.toml`` cannot be trusted; every gate decision must refuse."""


@dataclass(frozen=True)
class ProtectedRule:
    repo: str
    mode: str
    paths: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class SharedPolicy:
    gated_repos: frozenset[str] = frozenset()
    gated_ruleset_names: frozenset[str] = frozenset()
    protected: tuple[ProtectedRule, ...] = ()


_lock = threading.Lock()
_cached: tuple[tuple[str, int, int, int], SharedPolicy] | None = None


def _bad(path: Path, message: str) -> AgentGatePolicyError:
    return AgentGatePolicyError(f"agent-gate policy unreadable ({path}): {message}")


def _unknown(
    table: dict[str, Any], allowed: tuple[str, ...], where: str, path: Path
) -> None:
    extra = sorted(set(table) - set(allowed))
    if extra:
        raise _bad(path, f"unknown key(s) in {where}: {', '.join(extra)}")


def _str_list(table: dict[str, Any], key: str, where: str, path: Path) -> list[str]:
    values = table.get(key, [])
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise _bad(path, f"{where}.{key} must be a list of strings")
    return [v.strip() for v in values]


def _slug(value: Any, where: str, path: Path) -> str:
    if not isinstance(value, str) or not _SLUG.match(value.strip()):
        raise _bad(path, f"{where} must be an 'owner/repo' string")
    return value.strip().lower()


def _parse_rule(entry: Any, index: int, path: Path) -> ProtectedRule:
    where = f"protected[{index}]"
    if not isinstance(entry, dict):
        raise _bad(path, f"{where} must be a table")
    _unknown(entry, ("repo", "mode", "paths"), where, path)
    mode = entry.get("mode")
    if mode not in MODES:
        raise _bad(path, f"{where}.mode must be one of {', '.join(MODES)}")
    globs = _str_list(entry, "paths", where, path)
    if not globs:
        raise _bad(path, f"{where}.paths must be a non-empty list")
    try:
        globs = [normalize_policy_glob(g) for g in globs]
        patterns = tuple(compile_glob(g) for g in globs)
    except ValueError as exc:
        raise _bad(path, f"{where}.paths: {exc}") from exc
    return ProtectedRule(
        _slug(entry.get("repo"), f"{where}.repo", path), mode, tuple(globs), patterns
    )


def _parse_gated(table: Any, path: Path) -> tuple[frozenset[str], frozenset[str]]:
    if not isinstance(table, dict):
        raise _bad(path, "gated must be a table")
    _unknown(table, ("repos", "ruleset_names"), "gated", path)
    repos = [
        _slug(r, "gated.repos entry", path)
        for r in _str_list(table, "repos", "gated", path)
    ]
    names = _str_list(table, "ruleset_names", "gated", path)
    return frozenset(repos), frozenset(n.lower() for n in names)


def parse_policy(text: str, path: Path) -> SharedPolicy:
    """Parse and validate *text*; raises :class:`AgentGatePolicyError`."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise _bad(path, f"not valid TOML: {exc}") from exc
    _unknown(data, ("version", "gated", "protected"), "top level", path)
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise _bad(path, "version must be 1")
    repos, names = _parse_gated(data.get("gated", {}), path)
    entries = data.get("protected", [])
    if not isinstance(entries, list):
        raise _bad(path, "protected must be an array of tables")
    rules = tuple(_parse_rule(e, i, path) for i, e in enumerate(entries))
    return SharedPolicy(repos, names, rules)


def shared_policy() -> SharedPolicy:
    """The current shared policy (cached per inode, mtime and size); missing file means empty.

    Raises:
        AgentGatePolicyError: the file exists but is unreadable or invalid.
    """
    global _cached
    path = policy_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return SharedPolicy()
    except OSError as exc:  # includes NotADirectoryError: fail closed
        raise _bad(path, str(exc)) from exc
    key = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
    with _lock:
        if _cached is None or _cached[0] != key:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise _bad(path, str(exc)) from exc
            _cached = (key, parse_policy(text, path))
        return _cached[1]


def reset_shared_policy() -> None:
    """Forget the cached parse (tests only)."""
    global _cached
    with _lock:
        _cached = None
