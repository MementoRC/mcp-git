"""``[policy]`` table of identities.toml (issue #362).

``strict`` is read once (at startup, or on first use) and then pinned: a later
edit of the file logs a warning and keeps the startup value. ``owner_logins``,
``gated_repos`` and ``gated_ruleset_names`` follow the file (an mtime change
invalidates the cache).
"""

import logging
import threading
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from .config import IdentityError, config_path

logger = logging.getLogger(__name__)

__all__ = [
    "Policy",
    "current_policy",
    "gate_policy",
    "init_policy",
    "is_strict",
    "reset_policy",
]


DEFAULT_GATED_RULESETS = ("oracle-ruleset",)


@dataclass(frozen=True)
class Policy:
    strict: bool = False
    owner_logins: frozenset[str] = frozenset()
    gated_repos: frozenset[str] = frozenset()
    gated_ruleset_names: frozenset[str] = frozenset(DEFAULT_GATED_RULESETS)


_lock = threading.Lock()
_cached: tuple[tuple[str, int], Policy] | None = None
_startup: Policy | None = None
_warned: set[tuple[str, int]] = set()


def _parse(path: Path) -> Policy:
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("policy", {})
    except (OSError, ValueError) as exc:
        raise IdentityError(f"identity map {path} is invalid: {exc}") from exc
    if not isinstance(table, dict):
        raise IdentityError(f"identity map {path}: policy must be a table")
    strict = table.get("strict", False)
    if not isinstance(strict, bool):
        raise IdentityError(f"identity map {path}: policy.strict must be a boolean")
    return Policy(
        strict,
        _names(table, "owner_logins", [], path),
        _names(table, "gated_repos", [], path),
        _names(table, "gated_ruleset_names", list(DEFAULT_GATED_RULESETS), path),
    )


def _names(table: dict, key: str, default: list[str], path: Path) -> frozenset[str]:
    """A lower-cased, stripped set from a list-of-strings key."""
    values = table.get(key, default)
    if not isinstance(values, list) or not all(isinstance(x, str) for x in values):
        raise IdentityError(
            f"identity map {path}: policy.{key} must be a list of strings"
        )
    return frozenset(x.strip().lower() for x in values)


def _load() -> tuple[tuple[str, int], Policy]:
    """Policy for the file's current mtime; absent file means defaults."""
    global _cached
    path = config_path()
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return ("", 0), Policy()
    if _cached is None or _cached[0] != key:
        _cached = (key, _parse(path))
    return _cached


def init_policy() -> Policy:
    """Read the policy once and pin ``strict`` for the process lifetime."""
    global _startup
    with _lock:
        if _startup is None:
            _startup = _load()[1]
        return _startup


def current_policy() -> Policy:
    """The live policy; an invalid reload falls back to the startup copy."""
    try:
        return gate_policy()
    except IdentityError as exc:
        logger.warning("Ignoring invalid identity policy on reload: %s", exc)
        return init_policy()


def gate_policy() -> Policy:
    """The live policy for merge-gate decisions.

    Raises:
        IdentityError: the file is currently invalid. The gate must fail closed
            rather than use the startup copy, which may lack newer gates.
    """
    startup = init_policy()
    with _lock:
        key, fresh = _load()
        if fresh.strict != startup.strict and key not in _warned:
            _warned.add(key)
            logger.warning(
                "identities.toml policy.strict changed on reload; restart the "
                "server to apply it (keeping strict=%s)",
                startup.strict,
            )
        return replace(fresh, strict=startup.strict)


def is_strict() -> bool:
    return init_policy().strict


def reset_policy() -> None:
    """Forget the pinned startup value and caches (tests only)."""
    global _cached, _startup
    with _lock:
        _cached = None
        _startup = None
        _warned.clear()
