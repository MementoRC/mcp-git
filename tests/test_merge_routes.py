"""Pure matchers for merge-capable GitHub routes (board seq 68)."""

import pytest

from mcp_server_git.identity.merge_routes import (
    MERGE_GRAPHQL_FIELDS,
    gh_merge_route,
    graphql_merge_field,
    rest_merge_slug,
)


@pytest.mark.parametrize(
    ("method", "path", "slug"),
    [
        ("PUT", "/repos/acme/widget/pulls/3/merge", "acme/widget"),
        ("put", "repos/acme/widget/pulls/3/merge?x=1", "acme/widget"),
        ("POST", "/repos/acme/widget/merges", "acme/widget"),
    ],
)
def test_rest_merge_slug_returns_repo_when_route_merges(method, path, slug):
    assert rest_merge_slug(method, path) == slug


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/repos/acme/widget/pulls/3/merge"),
        ("POST", "/repos/acme/widget/pulls/3/merge"),
        ("PUT", "/repos/acme/widget/merges"),
        ("PUT", "/repos/acme/widget/pulls/3/update-branch"),
        ("POST", "/repos/acme/widget/pulls/3/comments"),
        ("GET", "/repos/acme/widget/rulesets"),
    ],
)
def test_rest_merge_slug_returns_none_when_route_does_not_merge(method, path):
    assert rest_merge_slug(method, path) is None


@pytest.mark.parametrize("field", sorted(MERGE_GRAPHQL_FIELDS))
def test_graphql_merge_field_returns_field_when_every_merge_mutation_is_used(field):
    query = f"mutation {{ a: {field} (input: {{}}) {{ clientMutationId }} }}"
    assert graphql_merge_field(query) == field


def test_graphql_merge_field_returns_field_when_comment_sits_before_arguments():
    query = "mutation { mergePullRequest # note\n (input: {}) { clientMutationId } }"
    assert graphql_merge_field(query) == "mergePullRequest"


@pytest.mark.parametrize(
    "query",
    [
        'query { repository(owner: "a", name: "b") { mergeCommitAllowed } }',
        'mutation { resolveReviewThread(input: {threadId: "x"}) { clientMutationId } }',
        "mutation { disablePullRequestAutoMerge(input: {}) { clientMutationId } }",
    ],
)
def test_graphql_merge_field_returns_none_when_document_does_not_merge(query):
    assert graphql_merge_field(query) is None


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["pr", "merge", "7", "--squash"], (True, None)),
        (
            ["api", "-X", "PUT", "repos/acme/widget/pulls/7/merge"],
            (True, "acme/widget"),
        ),
        (["api", "repos/acme/widget/merges", "-f", "base=main"], (True, "acme/widget")),
        (
            [
                "api",
                "graphql",
                "-f",
                "query=mutation { mergePullRequest(input: {}) { x } }",
            ],
            (True, None),
        ),
        (["pr", "close", "7"], (False, None)),
        (["api", "repos/acme/widget/pulls/7"], (False, None)),
        ([], (False, None)),
    ],
)
def test_gh_merge_route_classifies_when_argv_is_given(args, expected):
    assert gh_merge_route(args) == expected
