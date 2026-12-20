"""Oracle approver config (issue #398).

``MCP_GIT_ORACLE_CONFIG`` (default ``~/.config/mcp-git/oracle.toml``)::

    app_id = 6065931
    private_key_file = "/home/me/.config/mcp-git/oracle.pem"   # chmod 600
    installation_id = 123                                      # optional

    [[repos]]
    slug = "owner/repo"
    guard_workflow = "oracle-guard.yml"
    # optional; without it every PR goes through the full gate
    protected_source = { kind = "acceptance_yml", path = ".acceptance.yml" }
    # or: { kind = "guard_workflow_input", inputs = ["oracle-path", "manifest-path"] }

``acceptance_yml`` reads ``protected.paths`` from *path* (default
``.acceptance.yml``); ``guard_workflow_input`` reads the named ``with:`` inputs
of the guard workflow file (``.github/workflows/<guard_workflow>``). Both are
read at the PR's base commit.

Parsed strictly: an unknown key, a wrong type, a missing file or a loose key
file raises :class:`OracleConfigError`.
"""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..identity.config import IdentityError, require_strict_private_key

__all__ = [
    "CONFIG_ENV_VAR",
    "OracleConfig",
    "OracleConfigError",
    "OracleRepo",
    "ProtectedSource",
    "config_path",
    "load_config",
]

CONFIG_ENV_VAR = "MCP_GIT_ORACLE_CONFIG"
DEFAULT_CONFIG = "~/.config/mcp-git/oracle.toml"
_TOP_KEYS = frozenset({"app_id", "private_key_file", "installation_id", "repos"})
_REPO_KEYS = frozenset({"slug", "guard_workflow", "guard_event", "protected_source"})
DEFAULT_GUARD_EVENT = "pull_request_target"
ACCEPTANCE_YML = "acceptance_yml"
GUARD_WORKFLOW_INPUT = "guard_workflow_input"
DEFAULT_ACCEPTANCE_PATH = ".acceptance.yml"


class OracleConfigError(Exception):
    """The oracle config is missing, malformed or unsafe."""


@dataclass(frozen=True)
class ProtectedSource:
    """Where a repo's protected paths live (read at the PR's base commit).

    ``path`` is the file in the repo; ``inputs`` are the guard-workflow ``with:``
    input names (``guard_workflow_input`` only).
    """

    kind: str
    path: str
    inputs: tuple[str, ...] = ()


@dataclass(frozen=True)
class OracleRepo:
    slug: str
    guard_workflow: str
    guard_event: str = DEFAULT_GUARD_EVENT
    protected_source: ProtectedSource | None = None


@dataclass(frozen=True)
class OracleConfig:
    app_id: int
    private_key_file: Path
    repos: tuple[OracleRepo, ...]
    installation_id: int | None = None

    def repo(self, slug: str) -> OracleRepo | None:
        """The configured repo for *slug* (case-insensitive), or None."""
        wanted = slug.lower()
        return next((r for r in self.repos if r.slug.lower() == wanted), None)


def config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG).expanduser()


def _positive_int(table: dict[str, Any], key: str) -> int:
    value = table.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise OracleConfigError(f"oracle config: {key} must be a positive integer")
    return value


def _string(table: dict[str, Any], key: str, where: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise OracleConfigError(
            f"oracle config: {where}{key} must be a non-empty string"
        )
    return value


def _check_keys(table: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise OracleConfigError(f"oracle config: unknown key(s) in {where}: {unknown}")


def _parse_source(raw: object, guard_workflow: str) -> ProtectedSource | None:
    if raw is None:
        return None
    where = "protected_source "
    if not isinstance(raw, dict):
        raise OracleConfigError("oracle config: protected_source must be a table")
    kind = _string(raw, "kind", where)
    if kind == ACCEPTANCE_YML:
        _check_keys(raw, frozenset({"kind", "path"}), "protected_source")
        path = _string(raw, "path", where) if "path" in raw else DEFAULT_ACCEPTANCE_PATH
        return ProtectedSource(kind, path)
    if kind == GUARD_WORKFLOW_INPUT:
        _check_keys(raw, frozenset({"kind", "inputs"}), "protected_source")
        inputs = raw.get("inputs")
        if (
            not isinstance(inputs, list)
            or not inputs
            or not all(isinstance(i, str) and i.strip() for i in inputs)
        ):
            raise OracleConfigError(
                "oracle config: protected_source inputs must be a non-empty "
                "list of strings"
            )
        return ProtectedSource(
            kind, f".github/workflows/{guard_workflow}", tuple(inputs)
        )
    raise OracleConfigError(f"oracle config: unknown protected_source kind {kind!r}")


def _parse_repo(entry: object) -> OracleRepo:
    if not isinstance(entry, dict):
        raise OracleConfigError("oracle config: each [[repos]] entry must be a table")
    _check_keys(entry, _REPO_KEYS, "[[repos]]")
    slug = _string(entry, "slug", "[[repos]] ")
    owner, _, name = slug.partition("/")
    if not owner or not name or "/" in name:
        raise OracleConfigError(f"oracle config: slug {slug!r} must be owner/repo")
    event = (
        _string(entry, "guard_event", "[[repos]] ") if "guard_event" in entry else None
    )
    guard_workflow = _string(entry, "guard_workflow", "[[repos]] ")
    return OracleRepo(
        slug,
        guard_workflow,
        event or DEFAULT_GUARD_EVENT,
        _parse_source(entry.get("protected_source"), guard_workflow),
    )


def _parse_repos(raw: object) -> tuple[OracleRepo, ...]:
    if not isinstance(raw, list):
        raise OracleConfigError("oracle config: repos must be an array of tables")
    repos = tuple(_parse_repo(entry) for entry in raw)
    slugs = [r.slug.lower() for r in repos]
    duplicates = sorted({s for s in slugs if slugs.count(s) > 1})
    if duplicates:
        raise OracleConfigError(f"oracle config: duplicate repo slug(s): {duplicates}")
    return repos


def _require_outside_worktree(key_file: Path) -> None:
    """The App key must not live in a git working tree (agent-writable)."""
    for parent in key_file.resolve().parents:
        if (parent / ".git").exists():
            raise OracleConfigError(
                f"oracle config: private_key_file {key_file} is inside the git "
                f"working tree {parent}; keep the key outside agent-writable trees"
            )


def _parse(data: dict[str, Any]) -> OracleConfig:
    _check_keys(data, _TOP_KEYS, "the top level")
    app_id = _positive_int(data, "app_id")
    key_file = Path(_string(data, "private_key_file", "")).expanduser()
    _require_outside_worktree(key_file)
    try:
        require_strict_private_key("oracle", key_file)
    except IdentityError as exc:
        raise OracleConfigError(str(exc)) from None
    installation = (
        _positive_int(data, "installation_id") if "installation_id" in data else None
    )
    return OracleConfig(
        app_id=app_id,
        private_key_file=key_file,
        repos=_parse_repos(data.get("repos", [])),
        installation_id=installation,
    )


def load_config(path: Path | None = None) -> OracleConfig:
    """Load and validate the oracle config; raise :class:`OracleConfigError`."""
    target = path or config_path()
    try:
        with target.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        raise OracleConfigError(f"oracle config {target} not found") from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise OracleConfigError(f"oracle config {target} unreadable: {exc}") from None
    return _parse(data)
