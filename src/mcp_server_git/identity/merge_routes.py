"""Merge-capable GitHub routes (board oracle-git-configuration seq 68).

Pure matchers used by :mod:`merge_gate`; nothing here does I/O.

* REST: ``PUT /repos/{o}/{r}/pulls/{n}/merge`` and ``POST /repos/{o}/{r}/merges``.
* GraphQL root mutations that merge, auto-merge or enqueue a merge.
* ``gh pr merge`` and ``gh api`` calls that reach either of the above.
"""

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

__all__ = [
    "MERGE_GRAPHQL_FIELDS",
    "gh_merge_route",
    "graphql_merge_field",
    "rest_merge_slug",
]

_S = r"[^/]+"
_PR_MERGE = re.compile(rf"repos/({_S})/({_S})/pulls/\d+/merge")
_BRANCH_MERGE = re.compile(rf"repos/({_S})/({_S})/merges")

# GraphQL root mutation fields that land (or schedule) a merge.
MERGE_GRAPHQL_FIELDS: frozenset[str] = frozenset(
    {
        "mergePullRequest",
        "enablePullRequestAutoMerge",
        "enqueuePullRequest",
        "mergeBranch",
    }
)
_GRAPHQL_FIELD = re.compile(
    r"\b(" + "|".join(sorted(MERGE_GRAPHQL_FIELDS)) + r")\b\s*\("
)
_GRAPHQL_COMMENT = re.compile(r"#[^\n\r]*")


def _path_of(endpoint: str) -> str:
    return urlsplit(endpoint).path.strip("/")


def rest_merge_slug(method: str, endpoint: str) -> str | None:
    """``owner/repo`` when ``METHOD endpoint`` is a merge route, else None."""
    verb = method.upper()
    pattern = {"PUT": _PR_MERGE, "POST": _BRANCH_MERGE}.get(verb)
    found = pattern.fullmatch(_path_of(endpoint)) if pattern else None
    return f"{found.group(1)}/{found.group(2)}" if found else None


def graphql_merge_field(query: str) -> str | None:
    """The merge mutation field a GraphQL document calls, else None."""
    found = _GRAPHQL_FIELD.search(_GRAPHQL_COMMENT.sub(" ", query))
    return found.group(1) if found and "mutation" in query else None


def gh_merge_route(args: Sequence[str]) -> tuple[bool, str | None]:
    """``(is_merge, slug)`` for a ``gh`` argv.

    ``gh pr merge`` merges the checkout's repo (slug None: the caller knows
    it). ``gh api`` is a merge when an argument is a merge route (slug from the
    route) or carries a merge mutation (slug None).
    """
    if list(args[:2]) == ["pr", "merge"]:
        return True, None
    if not args or args[0] != "api":
        return False, None
    for arg in args[1:]:
        slug = rest_merge_slug("PUT", arg) or rest_merge_slug("POST", arg)
        if slug:
            return True, slug
        if graphql_merge_field(arg):
            return True, None
    return False, None
