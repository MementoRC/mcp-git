"""Convention guard (#399): no registered tool can approve a PR review.

The server must never be able to approve/submit a PR review or send arbitrary
GitHub mutations. Three layers enforce this:

1. No tool schema (at any nesting depth) exposes a generic-request field
   (method, endpoint, url, request, event...).
2. No source file contains an APPROVE literal/event, a review or merge GraphQL
   mutation name, or a POST/PUT/PATCH to a ``/reviews`` URL.
3. ``github_graphql_query`` refuses review mutations before any network call.

Allowlists are pinned to the exact property or finding (never a whole tool or
file), so any additional finding in an allowlisted file still fails.

If a review/approve path is ever added, it MUST first carry a gated-repo
APPROVE refusal, mirroring ``merges_pr`` and
``identity/merge_gate.refuse_if_gated_merge_tool``, plus a test proving it, and
only then be pinned in ``SOURCE_ALLOWLIST`` with a reason.

Known static-scan limits: a URL held only in a variable (or built by a helper
call) is unresolved and not inspected, as is a string-concatenated "APPROVE"
outside a GraphQL document; only string constants, f-strings, ``+``
concatenation and ``.format()`` receivers are folded. Writes to non-review
endpoints are intentionally not blocked (PR/issue tools write legitimately).
"""

import ast
from unittest.mock import MagicMock, patch

import pytest

from mcp_server_git.github import workflow_actions
from mcp_server_git.lean.interface import GitLeanInterface
from mcp_server_git.utils.tool_failure import ToolFailure
from tests._approve_guard_scan import (
    FORBIDDEN_PARAMS,
    SRC,
    findings,
    scan_sources,
    schema_property_names,
)

# {tool_name: {property: reason}} for exact, documented exceptions.
PARAM_ALLOWLIST: dict[str, dict[str, str]] = {
    "github_list_workflow_runs": {
        "event": (
            "read-only filter on the workflow trigger event "
            "(push, pull_request...), not a review event"
        ),
    },
}

# {relative_path: {finding: reason}} pinned to the exact finding label.
SOURCE_ALLOWLIST: dict[str, dict[str, str]] = {
    "github/review_threads.py": {
        "mutation name: addPullRequestReviewThreadReply": (
            "replies to a review thread; does not create, submit or approve"
        ),
    },
    "identity/merge_routes.py": {
        "mutation name: mergePullRequest": "gate list that refuses merges",
        "mutation name: enablePullRequestAutoMerge": "gate list that refuses merges",
    },
}


def _registry() -> dict:
    return GitLeanInterface(MagicMock(), MagicMock(), MagicMock()).tool_registry


_TOOLS = _registry()


def test_registry_enumerates_many_tools_when_interface_built():
    assert len(_TOOLS) > 50


@pytest.mark.parametrize("name", sorted(_TOOLS))
def test_tool_schema_has_no_generic_request_field_when_registered(name):
    props = schema_property_names(_TOOLS[name].schema)
    offending = (props & FORBIDDEN_PARAMS) - set(PARAM_ALLOWLIST.get(name, {}))
    assert offending == set(), f"{name} exposes {sorted(offending)}"


def test_param_allowlist_is_exact_when_enumerated():
    for name, allowed in PARAM_ALLOWLIST.items():
        assert name in _TOOLS, f"stale allowlist entry (missing tool): {name}"
        props = schema_property_names(_TOOLS[name].schema)
        for prop, reason in allowed.items():
            assert reason.strip(), (name, prop)
            assert prop in FORBIDDEN_PARAMS and prop in props, (name, prop)


def test_source_has_no_approve_path_when_scanned_outside_allowlist():
    unexpected = {}
    for path, hits in scan_sources().items():
        extra = [h for h in hits if h not in SOURCE_ALLOWLIST.get(path, {})]
        if extra:
            unexpected[path] = extra
    assert unexpected == {}


def test_source_allowlist_entries_still_match_when_scanned():
    scanned = scan_sources()
    for path, pinned in SOURCE_ALLOWLIST.items():
        assert (SRC / path).is_file(), f"stale allowlist entry (missing): {path}"
        for finding, reason in pinned.items():
            assert reason.strip(), (path, finding)
            assert finding in scanned.get(path, []), f"stale entry: {path} {finding}"


def test_source_allowlist_pins_no_approve_when_entries_listed():
    for path, pinned in SOURCE_ALLOWLIST.items():
        for finding in pinned:
            assert "APPROVE" not in finding, (path, finding)
            assert "/reviews" not in finding, (path, finding)
            assert "submitPullRequestReview" not in finding, (path, finding)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('x = "APPROVE"', "APPROVE literal"),
        ('x = " approve "', "APPROVE literal"),
        ('q = "mutation { submitPullRequestReview }"', "mutation name"),
        ('q = "mutation { mergePullRequest }"', "mutation name"),
        ('q = "mutation { enablePullRequestAutoMerge }"', "mutation name"),
        ('q = "mutation { addPullRequest" + "Review(event: " + v + ")}"', "mutation"),
        ('q = "x(event: " + "APPROVE" + ")"', "APPROVE event in document"),
        ('q = f"x(event: APPROVE, id: {i})"', "APPROVE event in document"),
        ('await client.post(f"/repos/o/r/pulls/{n}/reviews", json=b)', "/reviews"),
        ('await client.put("/repos/o/r/pulls/1/reviews/2")', "/reviews"),
        ('await client.request("POST", f"/repos/o/r/pulls/{n}/reviews")', "/reviews"),
        ('await client.request(method="PATCH", url="/pulls/1/reviews")', "/reviews"),
        ('await client.request(verb, "/pulls/1/reviews")', "/reviews"),
        ('await client.request(method=verb, url="/pulls/1/reviews")', "/reviews"),
        ('await client.post(url="/pulls/1/reviews", json=b)', "/reviews"),
        ('await client.post("/pulls/" + str(n) + "/reviews")', "/reviews"),
        ('await client.post("/pulls/{}/reviews".format(n))', "/reviews"),
    ],
)
def test_findings_flags_review_writes_when_source_contains_them(source, expected):
    assert any(expected in f for f in findings(ast.parse(source)))


@pytest.mark.parametrize(
    "source",
    [
        'x = "approved by"',
        'await client.get("/repos/o/r/pulls/1/reviews")',
        'await client.request("GET", "/repos/o/r/pulls/1/reviews")',
        'await client.request(method="GET", path="/pulls/1/reviews")',
        'await client.post("/pulls/" + "1" + "/comments")',
        "await client.post(url=build_url(n))",
    ],
)
def test_findings_returns_nothing_when_source_is_benign(source):
    assert findings(ast.parse(source)) == []


def test_schema_property_names_finds_nested_fields_when_schema_nested():
    schema = {
        "properties": {
            "a": {"items": {"properties": {"url": {}}}},
            "b": {"anyOf": [{"properties": {"request": {}}}]},
        },
        "$defs": {"D": {"properties": {"method": {}}}},
    }
    assert schema_property_names(schema) >= {"a", "b", "url", "request", "method"}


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
