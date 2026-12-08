"""Enumerating AST guards for the GitHub credential path (issues #362, #366).

Walks every module under src/mcp_server_git. Nothing may define or import the
removed ``get_github_client``; every client is built inside
``github_client_context``; every registered GitHub tool carries ``@github_tool``;
and no ``except Exception`` can swallow an ``IdentityRefused``.
"""

import ast
from pathlib import Path

from mcp_server_git.azure import check_run_logs as azure_check_run_ops
from mcp_server_git.github._tool import TOOL_MARKER
from mcp_server_git.lean.registry_github import _register_github_tools

SRC = Path(__file__).resolve().parents[1] / "src" / "mcp_server_git"
BROAD = {"Exception", "BaseException"}

# (relative path, enclosing function) -> why this broad handler cannot hide a refusal
BROAD_HANDLER_ALLOWLIST: dict[tuple[str, str], str] = {
    ("azure/api.py", "azure_client_context"): "Azure session cleanup",
    ("azure/api.py", "azure_get_build_status"): "Azure tool; no GitHub client",
    ("azure/api.py", "azure_get_build_logs"): "Azure tool; no GitHub client",
    ("azure/api.py", "_fetch_log_excerpt"): "Azure helper; no GitHub client",
    ("azure/api.py", "azure_get_failing_jobs"): "Azure tool; no GitHub client",
    ("azure/check_run_logs.py", "_fetch_line_counts"): "Azure-only request",
    (
        "github/_gh_runner.py",
        "_run_gh_command",
    ): "after broker.resolve; subprocess only",
    ("github/actions_policies.py", "_status_failure"): "reads an error body only",
    ("github/ci_logs.py", "_duration_seconds"): "timestamp parsing only",
    ("github/client.py", "github_client_context"): "session close in cleanup",
    ("github/contents.py", "_decode_content"): "base64 decoding only",
    ("github/fork_pr_approval.py", "_forbidden_failure"): "reads an error body only",
    ("github/issue_search.py", "github_bulk_update_issues"): "calls a wrapped tool",
    ("github/release_assets.py", "_load_upload_file"): "local file read only",
    ("github/release_assets.py", "_guess_content_type"): "mimetypes lookup only",
    ("github/workflow_dispatch.py", "_response_run_id"): "parses a response body",
    ("github/workflows.py", "_run_duration"): "timestamp parsing only",
}


def _modules() -> list[tuple[str, ast.Module]]:
    return [
        (path.relative_to(SRC).as_posix(), ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(SRC.rglob("*.py"))
    ]


def _walk_with_function(tree: ast.AST):
    """Yield ``(node, enclosing function name)`` for every node."""
    stack: list[tuple[ast.AST, str]] = [(tree, "<module>")]
    while stack:
        node, scope = stack.pop()
        yield node, scope
        inner = (
            node.name
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            else scope
        )
        stack.extend((child, inner) for child in ast.iter_child_nodes(node))


def _names(handler: ast.ExceptHandler) -> set[str]:
    kind = handler.type
    if kind is None:
        return {"BaseException"}
    nodes = kind.elts if isinstance(kind, ast.Tuple) else [kind]
    return {n.id for n in nodes if isinstance(n, ast.Name)}


def test_no_module_defines_or_imports_get_github_client_when_scanning():
    offenders = []
    for rel, tree in _modules():
        for node in ast.walk(tree):
            defines = (
                isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                and node.name == "get_github_client"
            )
            imports = isinstance(node, ast.ImportFrom | ast.Import) and any(
                a.name == "get_github_client" for a in node.names
            )
            if defines or imports:
                offenders.append(rel)
    assert offenders == []


def test_every_github_client_is_constructed_inside_client_context_when_scanning():
    built: set[tuple[str, str]] = set()
    helper_callers: set[tuple[str, str]] = set()
    for rel, tree in _modules():
        for node, scope in _walk_with_function(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id == "GitHubClient":
                built.add((rel, scope))
            if node.func.id == "_client_for":
                helper_callers.add((rel, scope))
    assert built == {("github/client.py", "_client_for")}
    assert helper_callers == {("github/client.py", "github_client_context")}


def test_scan_finds_the_known_client_construction_when_walking_source_tree():
    sites = [
        rel
        for rel, tree in _modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "GitHubClient"
    ]
    assert sites == ["github/client.py"]


class _Recorder:
    def __init__(self) -> None:
        self.tools: list = []

    def register_tool(self, tool) -> None:
        self.tools.append(tool)


def _registered_github_tools() -> list:
    recorder = _Recorder()
    _register_github_tools(recorder, None)
    return recorder.tools


def test_every_registered_github_tool_is_wrapped_when_enumerating_registry():
    tools = _registered_github_tools()
    assert len(tools) > 60
    unwrapped = [
        t.name for t in tools if not getattr(t.implementation, TOOL_MARKER, False)
    ]
    assert unwrapped == []


def test_azure_check_run_log_tool_is_wrapped_when_it_reads_a_github_check_run():
    impl = azure_check_run_ops.azure_get_logs_for_check_run
    assert getattr(impl, TOOL_MARKER, False) is True


def test_no_broad_except_swallows_identity_refused_when_scanning_tools():
    seen: set[tuple[str, str]] = set()
    offenders: list[tuple[str, str]] = []
    for rel, tree in _modules():
        if not rel.startswith(("github/", "azure/")) or rel == "github/_tool.py":
            continue
        for node, scope in _walk_with_function(tree):
            if not isinstance(node, ast.Try):
                continue
            kinds_before: set[str] = set()
            for handler in node.handlers:
                broad = _names(handler) & BROAD
                if broad and "IdentityRefused" not in kinds_before:
                    seen.add((rel, scope))
                    if (rel, scope) not in BROAD_HANDLER_ALLOWLIST:
                        offenders.append((rel, scope))
                kinds_before |= _names(handler)
    assert offenders == []
    assert set(BROAD_HANDLER_ALLOWLIST) - seen == set()
