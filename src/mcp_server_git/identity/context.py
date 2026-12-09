"""Task-local active identity and call target (issues #340, #362)."""

import contextvars
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .app_api import valid_segment
from .config import IdentityError, RepoIdentity, identity_for_owner, identity_for_slug

logger = logging.getLogger(__name__)

__all__ = ["current_identity", "current_target", "identity_scope", "use_identity"]

current_identity: contextvars.ContextVar[RepoIdentity | None] = contextvars.ContextVar(
    "mcp_git_current_identity", default=None
)
current_target: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "mcp_git_current_target", default=None
)


@contextmanager
def use_identity(identity: RepoIdentity | None) -> Iterator[None]:
    """Make *identity* current for the enclosed block, then restore."""
    token = current_identity.set(identity)
    try:
        yield
    finally:
        current_identity.reset(token)


def _owner_only_label(parameters: dict[str, Any]) -> str | None:
    """Owner for owner-level calls: ``owner`` + ``owner_type``, or a bare ``org``."""
    owner = parameters.get("owner")
    if isinstance(owner, str) and "owner_type" in parameters:
        return owner
    org = parameters.get("org")
    return org if isinstance(org, str) and org else None


def _checked_segment(value: str, field: str) -> str:
    """A GitHub owner/repo name; ``..``, slashes or other path syntax would let
    the REST layer reach a repository the identity mapping never saw."""
    if not valid_segment(value):
        raise IdentityError(f"invalid {field}: not a GitHub owner/repository name")
    return value


def _target_of(parameters: dict[str, Any]) -> str | None:
    """``owner/repo`` for repo calls, a bare owner for owner-level calls."""
    owner = parameters.get("repo_owner")
    name = parameters.get("repo_name")
    if isinstance(owner, str) and isinstance(name, str):
        return (
            f"{_checked_segment(owner, 'repo_owner')}/"
            f"{_checked_segment(name, 'repo_name')}"
        )
    if owner is None and name is None:
        return _owner_only_label(parameters)
    return None


def _scoped_identity(target: str | None) -> RepoIdentity | None:
    if target is None:
        return None
    if "/" in target:
        return identity_for_slug(target)
    return identity_for_owner(target)


@contextmanager
def identity_scope(parameters: dict[str, Any]) -> Iterator[None]:
    """Activate the identity mapped to ``repo_owner``/``repo_name``, if any.

    Owner-level tools (``owner`` + ``owner_type``, no repo params) use
    :func:`identity_for_owner` instead. Also records the call's target for
    the broker.

    Raises:
        IdentityError: the map or the mapped env file is invalid. The tool
            entry points map it to ``IDENTITY_UNAVAILABLE``.
    """
    target = _target_of(parameters)
    identity = _scoped_identity(target)
    target_token = current_target.set(target)
    try:
        if identity is None:
            yield
            return
        logger.info("API call for %s using identity %s", target, identity.name)
        with use_identity(identity):
            yield
    finally:
        current_target.reset(target_token)
