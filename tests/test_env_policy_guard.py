"""Enumerating AST guard: every subprocess/dotenv site uses the child-env builder.

Walks every module under src/mcp_server_git. A new site fails this test until
it passes ``env=build_child_env(...)`` or is added to an allowlist with a reason.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "mcp_server_git"

SUBPROCESS_FUNCS = {"run", "Popen", "check_output", "call", "check_call"}
ASYNCIO_FUNCS = {"create_subprocess_exec", "create_subprocess_shell"}
OS_FUNCS = {"system", "popen"}
DOTENV_FUNCS = {"load_dotenv", "dotenv_values", "find_dotenv"}
BUILDERS = {"build_child_env", "_clean_git_env", "git_env"}
GIT_NETWORK_METHODS = {"fetch", "pull", "push", "clone", "submodule", "ls_remote"}

# GitPython constructors / escape hatches. Every child they start still passes
# through the git.cmd.safer_popen hook (git/_git_env.py), which replaces env.
GITPYTHON_ALLOWLIST: dict[tuple[str, str], str] = {
    ("git/_push_auth.py", "repo.git()"): "per-call -c credential override for push",
    ("git/_remote_ops.py", "Repo.clone_from"): "no repo yet; env= only adds identity",
}
# Network-capable GitPython calls: each must authenticate through the
# transport-auth gate (strict refusal, identity token) before running.
GIT_NETWORK_ALLOWLIST: dict[tuple[str, str], str] = {
    ("git/_push_auth.py", "git.push"): "run_push: resolve_push_auth + helper reset",
    ("git/_push_ops.py", "git.push"): "_push_regular: ensure_push_transport first",
    ("git/_remote_url.py", "git.ls_remote"): "--get-url expands a URL locally",
    ("git/_remote_ops.py", "git.pull"): "remote_transport_auth",
    ("git/_remote_ops.py", "git.fetch"): "remote_transport_auth",
    (
        "git/_submodule_ops.py",
        "git.submodule",
    ): "status is local; add/update/sync gated",
}

# (relative path, callee) -> reason. Must stay exactly in sync with the code.
SUBPROCESS_ALLOWLIST: dict[tuple[str, str], str] = {}
DOTENV_ALLOWLIST = {
    ("http_lean_server.py", "load_dotenv"): "startup load, before the strict scrub",
    ("lean/__main__.py", "load_dotenv"): "startup load, before the strict scrub",
    ("identity/config.py", "dotenv_values"): "reads env files, never loads os.environ",
}


def _callee(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    if isinstance(func, ast.Name):
        return func.id
    return None


def _uses_builder(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "env":
            return any(
                isinstance(n, ast.Call) and _callee(n) in BUILDERS
                for n in ast.walk(kw.value)
            )
    return False


def _classify(name: str) -> str | None:
    mod, _, attr = name.partition(".")
    if mod == "subprocess" and attr in SUBPROCESS_FUNCS:
        return "subprocess"
    if mod == "asyncio" and attr in ASYNCIO_FUNCS:
        return "subprocess"
    if mod == "os" and attr in OS_FUNCS:
        return "subprocess"
    if name in DOTENV_FUNCS or attr in DOTENV_FUNCS:
        return "dotenv"
    return None


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Map ``import x as y`` aliases to the real module name."""
    return {
        a.asname: a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for a in node.names
        if a.asname
    }


def _resolve_alias(name: str, aliases: dict[str, str]) -> str:
    head, dot, rest = name.partition(".")
    return f"{aliases.get(head, head)}{dot}{rest}"


def _scan() -> tuple[list[tuple[str, str, bool]], list[str]]:
    sites: list[tuple[str, str, bool]] = []
    bad_imports: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = _aliases(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in {
                "subprocess",
                "os",
            }:
                names = {a.name for a in node.names}
                if names & (SUBPROCESS_FUNCS | OS_FUNCS):
                    bad_imports.append(f"{rel}: from {node.module} import {names}")
            if isinstance(node, ast.Call) and (name := _callee(node)):
                name = _resolve_alias(name, aliases)
                kind = _classify(name)
                if kind:
                    sites.append(
                        (rel, name, kind == "subprocess" and _uses_builder(node))
                    )
    return sites, bad_imports


def test_resolve_alias_maps_aliased_subprocess_to_real_module_when_imported_as():
    tree = ast.parse("import subprocess as sp\nsp.run(['x'])\n")
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call))
    name = _resolve_alias(_callee(call) or "", _aliases(tree))
    assert name == "subprocess.run"
    assert _classify(name) == "subprocess"


def test_scan_finds_known_sites_when_walking_source_tree():
    sites, _ = _scan()
    assert len({rel for rel, _, _ in sites}) >= 10
    assert any(name == "subprocess.Popen" for _, name, _ in sites)


def test_no_module_imports_subprocess_functions_directly_when_scanning():
    _, bad_imports = _scan()
    assert bad_imports == []


def test_every_subprocess_site_uses_builder_or_is_allowlisted():
    sites, _ = _scan()
    offenders = {
        (rel, name)
        for rel, name, built in sites
        if _classify(name) == "subprocess" and not built
    }
    assert offenders - set(SUBPROCESS_ALLOWLIST) == set()


def test_subprocess_allowlist_has_no_stale_entries_when_sites_converted():
    sites, _ = _scan()
    unbuilt = {
        (rel, name)
        for rel, name, built in sites
        if _classify(name) == "subprocess" and not built
    }
    assert set(SUBPROCESS_ALLOWLIST) - unbuilt == set()


def _gitpython_name(node: ast.Call) -> str | None:
    """Name a GitPython invocation: ``git.<cmd>``, ``repo.git()``, ``Repo.clone_from``."""
    func = node.func
    if isinstance(func, ast.Name):
        return "Git()" if func.id == "Git" else None
    if not isinstance(func, ast.Attribute):
        return None
    if func.attr == "clone_from":
        return "Repo.clone_from"
    if func.attr == "git":
        return "repo.git()"
    if func.attr == "Git" and isinstance(func.value, ast.Name):
        return "Git()"
    base = func.value.func if isinstance(func.value, ast.Call) else func.value
    if isinstance(base, ast.Attribute) and base.attr == "git":
        return f"git.{func.attr}"
    return None


def _scan_gitpython() -> list[tuple[str, str, ast.Call]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and (name := _gitpython_name(node)):
                found.append((rel, name, node))
    return found


def test_scan_gitpython_finds_known_sites_when_walking_source_tree():
    names = {name for _, name, _ in _scan_gitpython()}
    assert {"git.push", "git.status", "repo.git()", "Repo.clone_from"} <= names


def test_every_gitpython_constructor_site_is_allowlisted_with_a_reason():
    found = {
        (rel, name)
        for rel, name, _ in _scan_gitpython()
        if name in {"Git()", "repo.git()", "Repo.clone_from"}
    }
    assert found == set(GITPYTHON_ALLOWLIST)
    assert all(GITPYTHON_ALLOWLIST.values())


def test_every_network_gitpython_call_is_enumerated_with_a_reason():
    found = {
        (rel, name)
        for rel, name, _ in _scan_gitpython()
        if name.startswith("git.") and name[4:] in GIT_NETWORK_METHODS
    }
    assert found == set(GIT_NETWORK_ALLOWLIST)
    assert all(GIT_NETWORK_ALLOWLIST.values())


def test_no_gitpython_call_passes_os_environ_as_env_when_scanning():
    offenders = [
        (rel, name)
        for rel, name, node in _scan_gitpython()
        for kw in node.keywords
        if kw.arg == "env"
        and any(
            isinstance(n, ast.Attribute) and n.attr == "environ"
            for n in ast.walk(kw.value)
        )
    ]
    assert offenders == []


def test_only_git_env_module_replaces_gitpython_spawn_when_scanning():
    patchers = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and target.attr in {
                        "safer_popen",
                        "execute",
                    }:
                        patchers.append(rel)
    assert patchers == ["git/_git_env.py"]


def test_gitpython_spawn_hook_is_installed_when_importing_git_package():
    import git.cmd

    import mcp_server_git.git  # noqa: F401

    assert getattr(git.cmd.safer_popen, "_mcp_git_env_hook", False)


def test_every_dotenv_site_is_allowlisted_and_allowlist_is_not_stale():
    sites, _ = _scan()
    found = {
        (rel, name.split(".")[-1])
        for rel, name, _ in sites
        if _classify(name) == "dotenv"
    }
    assert found == set(DOTENV_ALLOWLIST)
