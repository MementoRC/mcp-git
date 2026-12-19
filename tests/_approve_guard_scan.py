"""Static-scan helpers for tests/test_no_approve_path_guard.py (#399)."""

import ast
import re
from pathlib import Path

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
        "request",
        "route",
        "payload",
        "mutation",
    }
)

MUTATION_NAME = re.compile(
    r"(?:addPullRequestReview|submitPullRequestReview|approvePullRequest"
    r"|mergePullRequest|enablePullRequestAutoMerge)\w*"
)
APPROVE_EVENT = re.compile(r"\bevent\s*:\s*\"?APPROVE\b", re.IGNORECASE)
WRITE_METHODS = {"post", "put", "patch"}
URL_KWARGS = ("url", "path", "endpoint")


def schema_property_names(schema: object) -> set[str]:
    """Every property name at any depth (nested objects, items, $defs, anyOf)."""
    names: set[str] = set()
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            names |= set(props)
        for value in schema.values():
            names |= schema_property_names(value)
    elif isinstance(schema, list):
        for value in schema:
            names |= schema_property_names(value)
    return names


def string_of(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value
            for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = string_of(node.left), string_of(node.right)
        if left is None and right is None:
            return None
        return (left or "") + (right or "")
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        return string_of(node.func.value)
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
        urls = [_arg(call, 0, *URL_KWARGS)]
        urls += [k.value for k in call.keywords if k.arg in URL_KWARGS]
    elif attr == "request":
        method = _arg(call, 0, "method")
        verb = string_of(method) if method is not None else None
        # An unresolved (variable) verb is treated as a possible write.
        if verb is not None and verb.strip().lower() not in WRITE_METHODS:
            return False
        urls = [_arg(call, 1, *URL_KWARGS)]
    else:
        return False
    texts = [string_of(u) for u in urls if u is not None]
    return any(t is not None and "/reviews" in t for t in texts)


def _text_findings(text: str) -> set[str]:
    found = {f"mutation name: {m}" for m in MUTATION_NAME.findall(text)}
    if text.strip().lower() == "approve":
        found.add("APPROVE literal")
    if APPROVE_EVENT.search(text):
        found.add("APPROVE event in document")
    return found


def findings(tree: ast.AST) -> list[str]:
    """Line-independent finding labels, so allowlists can pin them exactly."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_review_write(node):
            found.add("write call to /reviews")
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Call)):
            text = string_of(node)
            if text is not None:
                found |= _text_findings(text)
    return sorted(found)


def scan_sources() -> dict[str, list[str]]:
    results: dict[str, list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        hits = findings(ast.parse(path.read_text(encoding="utf-8")))
        if hits:
            results[path.relative_to(SRC).as_posix()] = hits
    return results
