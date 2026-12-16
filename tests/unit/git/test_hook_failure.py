"""HOOK_ENV_MISSING_TOOL message reports the effective PATH (#388)."""

import os

from mcp_server_git.git.hook_failure import missing_tool_failure


def test_missing_tool_failure_includes_prefixes_and_full_effective_path(monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join(["/orig/a", "/orig/b"]))

    result = str(missing_tool_failure("x: not found", ["/pre/one", "/pre/two"]))

    assert "PATH prefixes tried: /pre/one, /pre/two" in result
    expected = os.pathsep.join(["/pre/one", "/pre/two", "/orig/a", "/orig/b"])
    assert f"Effective PATH: {expected}" in result


def test_missing_tool_failure_dedupes_prefix_already_on_path(monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join(["/pre/one", "/orig"]))

    result = str(missing_tool_failure("x: not found", ["/pre/one"]))

    assert f"Effective PATH: {os.pathsep.join(['/pre/one', '/orig'])}\n" in result


def test_missing_tool_failure_truncates_long_path_with_ellipsis_when_over_cap(
    monkeypatch,
):
    monkeypatch.setenv("PATH", "/" + "d" * 5000)

    result = str(missing_tool_failure("x: not found", ["/pre"]))

    line = next(ln for ln in result.splitlines() if ln.startswith("Effective PATH: "))
    value = line.removeprefix("Effective PATH: ")
    assert value.endswith("...")
    assert len(value) == 2003


def test_missing_tool_failure_reports_none_found_when_no_prefixes(monkeypatch):
    monkeypatch.setenv("PATH", "/orig")

    result = str(missing_tool_failure("x: not found", []))

    assert "(none found)" in result
    assert "Effective PATH: /orig" in result
