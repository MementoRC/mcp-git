"""Merge-capable GitHub routes (board oracle-git-configuration seq 68).

Pure matchers used by :mod:`merge_gate`; nothing here does I/O.

* REST: ``PUT /repos/{o}/{r}/pulls/{n}/merge`` and ``POST /repos/{o}/{r}/merges``.
* GraphQL root mutations that merge, auto-merge or enqueue a merge.
* ``gh pr merge`` and ``gh api`` calls that reach either of the above.
"""

import re
from collections.abc import Sequence
from urllib.parse import unquote, urlsplit

__all__ = [
    "MERGE_GRAPHQL_FIELDS",
    "UNKNOWN_TARGET",
    "gh_merge_route",
    "graphql_merge_field",
    "rest_merge_slug",
]

# Returned as the slug when a merge's repository cannot be determined; it has no
# "/", so the gate refuses it (fail closed).
UNKNOWN_TARGET = "?"

_S = r"[^/]+"
_PR_MERGE = re.compile(rf"repos/({_S})/({_S})/pulls/\d+/merge", re.IGNORECASE)
_BRANCH_MERGE = re.compile(rf"repos/({_S})/({_S})/merges", re.IGNORECASE)
_PR_URL = re.compile(r"https?://[^/\s]+/([^/\s]+)/([^/\s]+)/pull/\d+", re.IGNORECASE)

# GraphQL root mutation fields that land (or schedule) a merge.
MERGE_GRAPHQL_FIELDS: frozenset[str] = frozenset(
    {
        "mergePullRequest",
        "enablePullRequestAutoMerge",
        "enqueuePullRequest",
        "mergeBranch",
    }
)
# GraphQL ignores commas and the BOM like whitespace between a name and "(".
_GRAPHQL_FIELD = re.compile(
    r"\b(" + "|".join(sorted(MERGE_GRAPHQL_FIELDS)) + r")\b[\s,﻿]*\("
)
# Block strings, strings, then comments: a "#" inside a string is not a comment.
_GRAPHQL_LEXEME = re.compile(
    r'"""(?:\\"""|[^"]|"(?!""))*"""|"(?:\\.|[^"\\\n])*"|#[^\n\r]*'
)


def _blank_comment(found: re.Match[str]) -> str:
    return " " if found.group(0).startswith("#") else found.group(0)


def _path_of(endpoint: str) -> str:
    return unquote(urlsplit(endpoint).path).strip("/")


def rest_merge_slug(method: str, endpoint: str) -> str | None:
    """``owner/repo`` when ``METHOD endpoint`` is a merge route, else None."""
    verb = method.upper()
    pattern = {"PUT": _PR_MERGE, "POST": _BRANCH_MERGE}.get(verb)
    found = pattern.fullmatch(_path_of(endpoint)) if pattern else None
    return f"{found.group(1)}/{found.group(2)}" if found else None


def graphql_merge_field(query: str) -> str | None:
    """The merge mutation field a GraphQL document calls, else None."""
    found = _GRAPHQL_FIELD.search(_GRAPHQL_LEXEME.sub(_blank_comment, query))
    return found.group(1) if found and "mutation" in query else None


def _repo_flag(arg: str, following: str | None) -> str | None:
    """The value of a ``-R`` / ``--repo`` flag at *arg*, else None."""
    if arg in ("-R", "--repo"):
        return following or UNKNOWN_TARGET
    for prefix in ("--repo=", "-R"):
        if arg.startswith(prefix):
            return arg[len(prefix) :].lstrip("=")
    return None


def _slug_of_repo_value(value: str) -> str:
    """``[HOST/]OWNER/REPO`` -> ``OWNER/REPO`` (anything else is unknown)."""
    parts = [p for p in value.strip().split("/") if p]
    return "/".join(parts[-2:]) if len(parts) in (2, 3) else UNKNOWN_TARGET


def _pr_merge_target(args: Sequence[str]) -> str | None:
    """Repo named by ``--repo`` or a PR URL; UNKNOWN_TARGET if they disagree."""
    found: set[str] = set()
    for i, arg in enumerate(args):
        following = args[i + 1] if i + 1 < len(args) else None
        flag = _repo_flag(arg, following)
        if flag is not None:
            found.add(_slug_of_repo_value(flag).lower())
        url = _PR_URL.match(arg)
        if url:
            found.add(f"{url.group(1)}/{url.group(2)}".lower())
    if not found:
        return None
    return found.pop() if len(found) == 1 else UNKNOWN_TARGET


def _api_graphql_unreadable(args: Sequence[str]) -> bool:
    """``gh api graphql`` whose document comes from a file or stdin."""
    return any(
        a == "--input" or a.startswith("--input=") or "query=@" in a for a in args
    )


def gh_merge_route(args: Sequence[str]) -> tuple[bool, str | None]:
    """``(is_merge, slug)`` for a ``gh`` argv.

    ``gh pr merge`` targets the repo named by ``--repo``/``-R`` or a PR URL, else
    the checkout's (slug None: the caller knows it). ``gh api`` is a merge when
    an argument is a merge route (slug from the route) or carries a merge
    mutation. A GraphQL merge names its pull request by node id, so its repo is
    :data:`UNKNOWN_TARGET`, as is any ``gh api graphql`` document read from a
    file or stdin.
    """
    if list(args[:2]) == ["pr", "merge"]:
        return True, _pr_merge_target(args[2:])
    if not args or args[0] != "api":
        return False, None
    for arg in args[1:]:
        slug = rest_merge_slug("PUT", arg) or rest_merge_slug("POST", arg)
        if slug:
            return True, slug
        if graphql_merge_field(arg):
            return True, UNKNOWN_TARGET
    if "graphql" in args[1:] and _api_graphql_unreadable(args[1:]):
        return True, UNKNOWN_TARGET
    return False, None
