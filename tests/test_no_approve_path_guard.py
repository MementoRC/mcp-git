"""Convention guard (#399): no registered tool can approve a PR review.

The server must never be able to approve/submit a PR review or send arbitrary
GitHub mutations. Three layers enforce this:

1. No tool schema exposes a generic-request field (method, endpoint, event...).
2. No source file contains an APPROVE literal, a review-submitting GraphQL
   mutation name, or a POST/PUT/PATCH to a ``/reviews`` URL.
3. ``github_graphql_query`` refuses review mutations before any network call.

If a review/approve path is ever added, it MUST first carry a gated-repo
APPROVE refusal, mirroring ``merges_pr`` and
``identity/merge_gate.refuse_if_gated_merge_tool``, and only then be added to
``SOURCE_ALLOWLIST`` with a reason.

Known static-scan limit: a URL held only in a variable (or built by a helper
call) is unresolved and not inspected; only string constants, f-strings,
``+`` concatenation and ``.format()`` receivers are folded.
"""

import ast
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_server_git.github import workflow_actions
from mcp_server_git.lean.interface import GitLeanInterface
from mcp_server_git.utils.tool_failure import ToolFailure

SRC = Path(__file__).resolve().parents[1] / "src" / "mcp_server_git"

FORBIDDEN_PARAMS = frozenset(
    {
        "method",
        "http_method",
        "endpoint",
        "api_path",
        "url_path",
        "graphql_mutation",
        "review_event",
        "event",
    }
)

# {tool_name: reason} for tools that legitimately use a forbidden parameter name.
PARAM_ALLOWLIST: dict[str, str] = {
    "github_list_workflow_runs": (
        "`event` is a read-only filter on the workflow trigger event "
        "(push, pull_request...), not a review event"
    ),
}

# {relative_path: reason} for source files that legitimately match the scan.
SOURCE_ALLOWLIST: dict[str, str] = {
    "github/review_threads.py": (
        "addPullRequestReviewThreadReply replies to a review thread; it does "
        "not create, submit or approve a review"
    ),
}

REVIEW_MUTATION = re.compile(
    r"addPullRequestReview|submitPullRequestReview|approvePullRequest"
)
WRITE_METHODS = {"post", "put", "patch"}
URL_KWARGS = ("url", "path", "endpoint")


def _registry() -> dict:
    return GitLeanInterface(MagicMock(), MagicMock(), MagicMock()).tool_registry


def _string_of(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value
            for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _string_of(node.left), _string_of(node.right)
        if left is None and right is None:
            return None
        return (left or "") + (right or "")
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        return _string_of(node.func.value)
    return None


def _arg(call: ast.Call, index: int, *names: str) -> ast.expr | None:
    """Positional argument ``index`` or the first keyword named in ``names``."""
    if len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg in names), None)


def _is_review_write(call: ast.Call) -> bool:
    if not isinstance(call.func, ast.Attribute):
        return False
    attr = call.func.attr
    if attr in WRITE_METHODS:
        target = _arg(call, 0, *URL_KWARGS)
        # keyword URL may coexist with a positional arg only if it is the URL
        urls = [target] + [k.value for k in call.keywords if k.arg in URL_KWARGS]
    elif attr == "request":
        method = _arg(call, 0, "method")
        verb = _string_of(method) if method is not None else None
        if verb is None or verb.strip().lower() not in WRITE_METHODS:
            return False
        urls = [_arg(call, 1, *URL_KWARGS)]
    else:
        return False
    texts = [_string_of(u) for u in urls if u is not None]
    return any(t is not None and "/reviews" in t for t in texts)


def _findings(tree: ast.AST) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.strip().lower() == "approve":
                found.append(f"line {node.lineno}: APPROVE literal")
            if REVIEW_MUTATION.search(node.value):
                found.append(f"line {node.lineno}: review mutation name")
        if isinstance(node, ast.Call) and _is_review_write(node):
            found.append(f"line {node.lineno}: write call to /reviews")
    return found


def _scan_sources() -> dict[str, list[str]]:
    results: dict[str, list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        hits = _findings(ast.parse(path.read_text(encoding="utf-8")))
        if hits:
            results[path.relative_to(SRC).as_posix()] = hits
    return results


_TOOLS = _registry()


def test_registry_enumerates_many_tools_when_interface_built():
    assert len(_TOOLS) > 50


@pytest.mark.parametrize("name", sorted(_TOOLS))
def test_tool_schema_has_no_generic_request_field_when_registered(name):
    props = set(_TOOLS[name].schema.get("properties", {}))
    offending = props & FORBIDDEN_PARAMS
    if name in PARAM_ALLOWLIST:
        assert PARAM_ALLOWLIST[name].strip()
        return
    assert offending == set(), f"{name} exposes {sorted(offending)}"


def test_param_allowlist_names_registered_tools_when_enumerated():
    assert set(PARAM_ALLOWLIST) <= set(_TOOLS)


def test_source_has_no_approve_path_when_scanned_outside_allowlist():
    unexpected = {
        path: hits
        for path, hits in _scan_sources().items()
        if path not in SOURCE_ALLOWLIST
    }
    assert unexpected == {}


def test_source_allowlist_entries_still_match_when_scanned():
    scanned = _scan_sources()
    for path, reason in SOURCE_ALLOWLIST.items():
        assert reason.strip(), path
        assert (SRC / path).is_file(), f"stale allowlist entry (missing): {path}"
        assert path in scanned, f"stale allowlist entry (no match): {path}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('x = "APPROVE"', 1),
        ('x = " approve "', 1),
        ('q = "mutation { submitPullRequestReview }"', 1),
        ('await client.post(f"/repos/o/r/pulls/{n}/reviews", json=b)', 1),
        ('await client.put("/repos/o/r/pulls/1/reviews/2")', 1),
        ('await client.get("/repos/o/r/pulls/1/reviews")', 0),
        ('x = "approved by"', 0),
        ('await client.request("POST", f"/repos/o/r/pulls/{n}/reviews")', 1),
        ('await client.request("put", "/pulls/1/reviews/2", json=b)', 1),
        ('await client.request(method="PATCH", url="/pulls/1/reviews")', 1),
        ('await client.request("GET", "/repos/o/r/pulls/1/reviews")', 0),
        ('await client.request(method="GET", path="/pulls/1/reviews")', 0),
        ('await client.post(url="/pulls/1/reviews", json=b)', 1),
        ('await client.post(path=f"/pulls/{n}/reviews")', 1),
        ('await client.put(endpoint="/pulls/1/reviews/2")', 1),
        ('await client.post("/pulls/" + str(n) + "/reviews")', 1),
        ('await client.post(base + "/reviews")', 1),
        ('await client.post("/pulls/{}/reviews".format(n))', 1),
        ('await client.post("/pulls/" + "1" + "/comments")', 0),
        ("await client.post(url=build_url(n))", 0),
    ],
)
def test_findings_flags_review_writes_when_source_contains_them(source, expected):
    assert len(_findings(ast.parse(source))) == expected


@pytest.mark.asyncio
async def test_github_graphql_query_refuses_review_mutation_when_approve_requested():
    document = (
        'mutation { addPullRequestReview(input:{pullRequestId:"x", event: APPROVE})'
        " { clientMutationId } }"
    )
    client = MagicMock()
    implementation = _TOOLS["github_graphql_query"].implementation

    with patch.object(workflow_actions, "github_client_context") as ctx:
        ctx.return_value.__aenter__.return_value = client
        result = await implementation("o", "r", document)

    assert isinstance(result, ToolFailure)
    assert client.method_calls == []
    ctx.assert_not_called()
