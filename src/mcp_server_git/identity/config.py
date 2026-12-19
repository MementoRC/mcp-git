"""Per-repo GitHub identity map (issue #340).

``MCP_GIT_IDENTITIES`` (default ``~/.config/mcp-git/identities.toml``) maps
``Owner/repo`` slugs to an env file holding that identity's token, GPG key and
author/committer. An identity may also list ``owners = ["login", ...]``: only
those owners (case-insensitive, exact) get that identity for owner-level
resources such as GitHub Projects; repo slugs are never promoted to owner
level, and an owner listed under two identities makes the map invalid. Env files are read with ``dotenv_values`` only: never loaded
into ``os.environ``, and token values are never logged.

Fail closed: a broken map or env file raises :class:`IdentityError` rather than
falling back to the owner's credentials.
"""

import logging
import os
import stat
import threading
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

CONFIG_ENV_VAR = "MCP_GIT_IDENTITIES"
DEFAULT_CONFIG = "~/.config/mcp-git/identities.toml"

__all__ = [
    "AppSpec",
    "IdentityError",
    "RepoIdentity",
    "on_map_reload",
    "config_path",
    "identity_default",
    "identity_for_owner",
    "identity_for_slug",
]


class IdentityError(Exception):
    """A mapped (or possibly mapped) repo has no usable identity configuration."""


@dataclass(frozen=True)
class AppSpec:
    """A GitHub App credential source (no secret: the key stays on disk)."""

    app_id: int
    private_key_file: Path
    installation_id: int | None = None
    # Commit attribution for the App (an App has no env file to carry it).
    gpg_key: str | None = None
    author_name: str | None = None
    author_email: str | None = None
    committer_name: str | None = None
    committer_email: str | None = None


@dataclass(frozen=True)
class RepoIdentity:
    """Credentials and commit attribution for one mapped identity.

    Exactly one of ``token`` (static env file) and ``app`` is set.
    """

    name: str
    token: str | None = field(default=None, repr=False)
    gpg_key: str | None = None
    author_name: str | None = None
    author_email: str | None = None
    committer_name: str | None = None
    committer_email: str | None = None
    app: AppSpec | None = None

    def commit_env(self) -> dict[str, str]:
        """GIT_AUTHOR_*/GIT_COMMITTER_* for one commit subprocess only."""
        pairs = {
            "GIT_AUTHOR_NAME": self.author_name,
            "GIT_AUTHOR_EMAIL": self.author_email,
            "GIT_COMMITTER_NAME": self.committer_name or self.author_name,
            "GIT_COMMITTER_EMAIL": self.committer_email or self.author_email,
        }
        return {k: v for k, v in pairs.items() if v}


_Source = Path | AppSpec  # env file, or a GitHub App
_Entries = dict[str, tuple[str, _Source]]


class _IdentityMap(NamedTuple):
    repos: _Entries  # lowercased ``owner/repo`` slug -> (identity, source)
    owners: _Entries  # lowercased owner login -> (identity, source)
    default: tuple[str, _Source] | None = None  # the ``default = true`` identity


class _ParsedEntry(NamedTuple):
    env_file: _Source
    repos: list[str]
    owners: list[str]
    default: bool


# (path, mtime_ns) -> parsed map, or the invalid-map reason (a str).
_cache: dict[tuple[str, int], _IdentityMap | str] = {}
_cache_lock = threading.Lock()
_reload_hooks: list[Callable[[], None]] = []


def on_map_reload(hook: Callable[[], None]) -> None:
    """Run *hook* whenever ``identities.toml`` changes (token cache invalidation)."""
    if hook not in _reload_hooks:
        _reload_hooks.append(hook)


def config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG).expanduser()


def _str_list(name: str, entry: dict, key: str) -> list[str]:
    value = entry.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"identity '{name}': {key} must be a list of strings")
    return value


def _int_field(name: str, entry: dict, key: str) -> int:
    value = entry.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"identity '{name}': {key} must be a positive integer")
    return value


_ATTRIBUTION_KEYS = (
    "gpg_key",
    "author_name",
    "author_email",
    "committer_name",
    "committer_email",
)


def _opt_str(name: str, entry: dict, key: str) -> str | None:
    value = entry.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"identity '{name}': {key} must be a string")
    return value or None


def _parse_app(name: str, entry: dict) -> AppSpec:
    key_file = entry.get("private_key_file")
    if not isinstance(key_file, str):
        raise ValueError(f"identity '{name}': private_key_file must be a string")
    installation = (
        _int_field(name, entry, "installation_id")
        if "installation_id" in entry
        else None
    )
    return AppSpec(
        _int_field(name, entry, "app_id"),
        Path(key_file).expanduser(),
        installation,
        *(_opt_str(name, entry, key) for key in _ATTRIBUTION_KEYS),
    )


def _parse_source(name: str, entry: dict) -> _Source:
    """Exactly one credential source: ``env_file`` or ``app_id`` + key."""
    app_keys = {"app_id", "private_key_file", "installation_id"} & entry.keys()
    if "env_file" in entry and app_keys:
        raise ValueError(
            f"identity '{name}': set either env_file or app_id/private_key_file, "
            "not both"
        )
    if app_keys:
        return _parse_app(name, entry)
    env_file = entry.get("env_file")
    if not isinstance(env_file, str):
        raise ValueError(
            f"identity '{name}': env_file (or app_id + private_key_file) required"
        )
    return Path(env_file).expanduser()


def _parse_entry(name: str, entry: object) -> _ParsedEntry:
    if not isinstance(entry, dict):
        raise ValueError(f"identity '{name}' must be a table")
    default = entry.get("default", False)
    if not isinstance(default, bool):
        raise ValueError(f"identity '{name}': default must be a boolean")
    return _ParsedEntry(
        _parse_source(name, entry),
        _str_list(name, entry, "repos"),
        _str_list(name, entry, "owners"),
        default,
    )


def _parse(path: Path) -> _IdentityMap | str:
    """Parsed map, or the reason it is invalid."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        identities = data.get("identities", {})
        if not isinstance(identities, dict):
            raise ValueError("identities must be a table")
        repo_map: _Entries = {}
        owner_map: _Entries = {}
        default: tuple[str, _Source] | None = None
        for name, entry in identities.items():
            env_file, repos, owners, is_default = _parse_entry(name, entry)
            if is_default:
                if default is not None:
                    raise ValueError(
                        f"default = true on both '{default[0]}' and '{name}'"
                    )
                default = (name, env_file)
            for slug in repos:
                seen = repo_map.get(slug.strip().lower())
                if seen and seen[0] != name:
                    raise ValueError(
                        f"repo '{slug}' is listed under both identities "
                        f"'{seen[0]}' and '{name}'"
                    )
                repo_map[slug.strip().lower()] = (name, env_file)
            for owner in owners:
                prior = owner_map.get(owner.strip().lower())
                if prior and prior[0] != name:
                    raise ValueError(
                        f"owner '{owner}' is listed under both identities "
                        f"'{prior[0]}' and '{name}'"
                    )
                owner_map[owner.strip().lower()] = (name, env_file)
        return _IdentityMap(repo_map, owner_map, default)
    except (OSError, ValueError) as exc:  # TOMLDecodeError is a ValueError
        logger.warning("Invalid identity map %s: %s", path, exc)
        return str(exc)


def _load_map() -> _IdentityMap:
    path = config_path()
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return _IdentityMap({}, {})
    with _cache_lock:
        if key not in _cache:
            if _cache:  # identities.toml changed: drop state derived from it
                for hook in _reload_hooks:
                    hook()
            _cache.clear()
            _cache[key] = _parse(path)
        loaded = _cache[key]
    if isinstance(loaded, str):
        raise IdentityError(f"identity map {path} is invalid: {loaded}")
    return loaded


def _loose_mode(name: str, key_file: Path, mode: int) -> IdentityError | None:
    if mode & 0o077:
        # Owner decision 2026-12-09: group/world-accessible keys are refused.
        return IdentityError(
            f"identity '{name}': private key {key_file} is "
            f"group/world accessible (mode {mode & 0o777:04o}); "
            f"chmod 600 {key_file}"
        )
    return None


def require_private_key(name: str, key_file: Path) -> None:
    """Refuse a missing, unreadable or group/world-accessible private key file."""
    try:
        mode = key_file.stat().st_mode
    except OSError:
        raise IdentityError(
            f"identity '{name}': private key {key_file} missing or unreadable"
        ) from None
    error = _loose_mode(name, key_file, mode)
    if error:
        raise error


def _strict_key_fd(name: str, key_file: Path) -> int:
    """Open *key_file* (no symlink) and vet that same descriptor; return it."""
    try:
        # O_NONBLOCK: opening a FIFO with no writer must not hang; it is then
        # rejected below as not a regular file.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        fd = os.open(key_file, flags)
    except OSError:
        raise IdentityError(
            f"identity '{name}': private key {key_file} missing or unreadable"
        ) from None
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise IdentityError(
                f"identity '{name}': private key {key_file} is not a regular file"
            )
        error = _loose_mode(name, key_file, mode)
        if error:
            raise error
    except BaseException:
        os.close(fd)
        raise
    return fd


def require_strict_private_key(name: str, key_file: Path) -> None:
    """Oracle-only check: the strict rules of :func:`read_private_key`."""
    os.close(_strict_key_fd(name, key_file))


def read_private_key(name: str, key_file: Path) -> str:
    """Strict read for the oracle key only: no symlink, regular file, mode 0600.

    The text is read from the very descriptor that was vetted (no TOCTOU).
    The identity map keeps the lenient :func:`require_private_key`.
    """
    with os.fdopen(_strict_key_fd(name, key_file)) as handle:
        return handle.read()


def _build_app(name: str, app: AppSpec) -> RepoIdentity:
    require_private_key(name, app.private_key_file)
    return RepoIdentity(
        name=name,
        app=app,
        gpg_key=app.gpg_key,
        author_name=app.author_name,
        author_email=app.author_email,
        committer_name=app.committer_name,
        committer_email=app.committer_email,
    )


def _build(name: str, env_file: _Source) -> RepoIdentity:
    if isinstance(env_file, AppSpec):
        return _build_app(name, env_file)
    try:
        values = dotenv_values(env_file) if env_file.is_file() else None
    except (OSError, UnicodeDecodeError):
        values = None
    if values is None:
        raise IdentityError(
            f"identity '{name}': env file {env_file} missing or unreadable"
        )
    token = values.get("GITHUB_TOKEN")
    if not token:
        raise IdentityError(f"identity '{name}': env file has no GITHUB_TOKEN")
    return RepoIdentity(
        name=name,
        token=token,
        gpg_key=values.get("GPG_SIGNING_KEY") or None,
        author_name=values.get("GIT_AUTHOR_NAME") or None,
        author_email=values.get("GIT_AUTHOR_EMAIL") or None,
        committer_name=values.get("GIT_COMMITTER_NAME") or None,
        committer_email=values.get("GIT_COMMITTER_EMAIL") or None,
    )


def identity_for_slug(slug: str) -> RepoIdentity | None:
    """Identity mapped to ``owner/repo`` (case-insensitive), else None.

    Raises:
        IdentityError: the map or the mapped env file is invalid.
    """
    hit = _load_map().repos.get(slug.strip().lower())
    return _build(*hit) if hit else None


def identity_for_owner(owner: str) -> RepoIdentity | None:
    """Identity for an owner-level resource (e.g. a GitHub Project), else None.

    Only an identity that explicitly lists the owner in its ``owners`` key
    (case-insensitive, exact) is returned. Repo slugs are never consulted: a
    repo mapping is not promoted to owner level. Otherwise the result is None,
    so the caller falls back to the default ``GITHUB_TOKEN``.

    Raises:
        IdentityError: the map is invalid (including an owner listed under two
            identities) or the mapped env file is invalid.
    """
    hit = _load_map().owners.get(owner.strip().lower())
    return _build(*hit) if hit else None


def identity_default() -> RepoIdentity | None:
    """The ``default = true`` identity, else None.

    Raises:
        IdentityError: the map or the default identity's env file is invalid.
    """
    hit = _load_map().default
    return _build(*hit) if hit else None
