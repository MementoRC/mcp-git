"""Owner-only operation detection (issue #362, PR 2; spec section H).

mcp-git never holds owner credentials (decision 3), so operations that need
owner/admin rights are refused, not retried:

* **Primary:** the ``requires_owner`` registry tag, checked by the lean dispatch
  before any request (:func:`refuse_if_owner_only_tool`).
* **Backstop:** :data:`OWNER_ONLY_REST` and :data:`OWNER_ONLY_GRAPHQL` catch an
  untagged or new tool in the GitHub client layer (:func:`check_rest`,
  :func:`check_graphql`). Read-only GETs are never listed.

Because every table hit is refused up front, no 403 mapping is needed for
these endpoints; a 403 elsewhere keeps its existing handling.
"""

import re
from urllib.parse import urlsplit

from .context import current_target
from .refusal import OWNER_OPERATION_REFUSED, IdentityRefused

__all__ = [
    "OWNER_ONLY_GRAPHQL",
    "OWNER_ONLY_REST",
    "check_graphql",
    "check_rest",
    "is_owner_only",
    "refuse_if_owner_only_tool",
]

_WRITE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_S = r"[^/]+"
_REPO = rf"repos/{_S}/{_S}"
_SUB = r"(?:/.*)?"

# (methods, path pattern relative to the API root, without a leading slash)
OWNER_ONLY_REST: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = tuple(
    (methods, re.compile(pattern))
    for methods, pattern in (
        (_WRITE, rf"{_REPO}/branches/.+/protection{_SUB}"),
        (_WRITE, rf"{_REPO}/rulesets{_SUB}"),
        (_WRITE, rf"orgs/{_S}/rulesets{_SUB}"),
        (frozenset({"PATCH", "DELETE"}), _REPO),
        (_WRITE, rf"{_REPO}/transfer"),
        (_WRITE, rf"{_REPO}/actions/permissions{_SUB}"),
        (_WRITE, rf"orgs/{_S}/actions/permissions{_SUB}"),
        (
            _WRITE,
            rf"orgs/{_S}/(?:actions|dependabot|codespaces)/(?:secrets|variables){_SUB}",
        ),
        (_WRITE, rf"orgs/{_S}/actions/runner-groups{_SUB}"),
        (_WRITE, rf"orgs/{_S}/hooks{_SUB}"),
        (
            _WRITE,
            rf"{_REPO}/(?:actions|dependabot|codespaces)/(?:secrets|variables){_SUB}",
        ),
        (_WRITE, rf"{_REPO}/environments/.+"),
        (_WRITE, rf"{_REPO}/collaborators{_SUB}"),
        (_WRITE, rf"{_REPO}/invitations{_SUB}"),
        (_WRITE, rf"{_REPO}/hooks{_SUB}"),
        (_WRITE, rf"{_REPO}/keys{_SUB}"),
        (_WRITE, rf"{_REPO}/(?:vulnerability-alerts|automated-security-fixes)"),
        (
            _WRITE,
            rf"{_REPO}/(?:private-vulnerability-reporting|code-scanning/default-setup)",
        ),
    )
)

# GraphQL root mutation fields that need admin rights on the repository.
OWNER_ONLY_GRAPHQL: frozenset[str] = frozenset(
    {
        "createBranchProtectionRule",
        "updateBranchProtectionRule",
        "deleteBranchProtectionRule",
        "createRepositoryRuleset",
        "updateRepositoryRuleset",
        "deleteRepositoryRuleset",
        "updateRepository",
        "deleteRepository",
        "transferRepository",
        "archiveRepository",
        "unarchiveRepository",
        "createRepositoryWebhook",
        "updateRepositoryWebhook",
        "deleteRepositoryWebhook",
        "createEnvironment",
        "updateEnvironment",
        "deleteEnvironment",
    }
)
_GRAPHQL_FIELD = re.compile(r"\b(" + "|".join(sorted(OWNER_ONLY_GRAPHQL)) + r")\b\s*\(")
_GRAPHQL_COMMENT = re.compile(r"#[^\n\r]*")


def _path_of(endpoint: str) -> str:
    return urlsplit(endpoint).path.strip("/")


def is_owner_only(method: str, endpoint: str) -> bool:
    """True when ``METHOD endpoint`` is on the owner-only table."""
    verb = method.upper()
    path = _path_of(endpoint)
    return any(
        verb in methods and pattern.fullmatch(path)
        for methods, pattern in OWNER_ONLY_REST
    )


def _refusal(what: str, gh_equivalent: str) -> IdentityRefused:
    hint = (
        f"{what} needs owner rights and mcp-git never holds owner credentials. "
        f"Do this in the GitHub web UI as the owner (or run {gh_equivalent} as the owner)."
    )
    return IdentityRefused(OWNER_OPERATION_REFUSED, current_target.get(), None, hint)


def check_rest(method: str, endpoint: str) -> None:
    """Refuse an owner-only REST call (backstop, client layer).

    Raises:
        IdentityRefused: ``OWNER_OPERATION_REFUSED``.
    """
    if is_owner_only(method, endpoint):
        path = _path_of(endpoint)
        raise _refusal(
            f"{method.upper()} /{path}", f"gh api -X {method.upper()} /{path}"
        )


def check_graphql(query: str) -> None:
    """Refuse a GraphQL document that mutates an owner-only field.

    Raises:
        IdentityRefused: ``OWNER_OPERATION_REFUSED``.
    """
    # Comments may sit between a field name and its arguments; drop them first.
    found = _GRAPHQL_FIELD.search(_GRAPHQL_COMMENT.sub(" ", query))
    if found and "mutation" in query:
        field = found.group(1)
        raise _refusal(f"GraphQL mutation {field}", "gh api graphql -f query=...")


def refuse_if_owner_only_tool(tool_name: str, requires_owner: bool) -> None:
    """Refuse a ``requires_owner``-tagged tool before any request is made.

    Raises:
        IdentityRefused: ``OWNER_OPERATION_REFUSED``.
    """
    if requires_owner:
        raise _refusal(f"Tool {tool_name}", "the equivalent gh api call")
