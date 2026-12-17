"""Abort and continue operations (rebase, merge, cherry-pick) for MCP Git Server."""

import subprocess

from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._gate_git_version import require_gate_git
from ._git_env import git_env
from ._git_exe import pin_git_argv
from ._incoming_paths import DIR_RENAMES, sequencer_todo_paths
from ._protected_paths import gated_call, staged_paths
from ._rebase_postcheck import continue_guarded
from .error_text import clean_git_error_text
from .hook_env import hook_missing_tool

__all__ = ["git_abort", "git_continue"]


def git_abort(repo: Repo, operation: str) -> str:
    """Abort ongoing operations (rebase, merge, cherry-pick)"""
    try:
        valid_operations = ["rebase", "merge", "cherry-pick"]
        if operation not in valid_operations:
            return fail(
                f"❌ Invalid operation '{operation}'. Valid operations: {', '.join(valid_operations)}"
            )

        # Perform abort using the same pattern as other operations
        if operation == "rebase":
            repo.git.rebase("--abort")
        elif operation == "merge":
            repo.git.merge("--abort")
        elif operation == "cherry-pick":
            repo.git.cherry_pick("--abort")

        return f"✅ Successfully aborted {operation}"

    except GitCommandError as e:
        return fail(
            f"❌ Abort {operation} failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Abort error: {str(e)}")


def _describe_continue_failure(
    result: subprocess.CompletedProcess[str],
    operation: str,
    working_dir: str | None = None,
) -> str:
    """Translate a failed `git <operation> --continue` into a helpful message."""
    # Failed - return stderr which contains the error message
    error_output = result.stderr.strip()
    if not error_output:
        error_output = result.stdout.strip()

    # Provide helpful error messages based on common scenarios
    if (
        "No rebase in progress" in error_output
        or "no merge in progress" in error_output
        or "no cherry-pick in progress" in error_output
    ):
        return fail(f"❌ No {operation} in progress to continue")
    if working_dir and (missing := hook_missing_tool(working_dir, error_output)):
        return missing
    if "conflicts" in error_output.lower():
        return fail(
            f"❌ Unresolved conflicts remain. Resolve conflicts before continuing {operation}"
        )
    elif "nothing to commit" in error_output.lower():
        return fail(
            f"❌ No changes to commit. Add changes before continuing {operation}"
        )
    else:
        return fail(f"❌ Continue {operation} failed: {error_output}")


def _continue_paths(repo: Repo, operation: str) -> list[str]:
    """Staged paths, plus the commits a rebase/cherry-pick still has to replay."""
    require_gate_git(repo, operation=f"{operation} --continue")
    try:
        paths = staged_paths(repo, strict=True)
    except GitCommandError as exc:
        raise IdentityRefused(
            PROTECTED_PATH_REFUSED,
            None,
            None,
            "staged paths could not be determined "
            f"({clean_git_error_text(exc.stderr, 'stderr')}); refusing (fail closed)",
        ) from exc
    if operation != "merge":
        paths += sequencer_todo_paths(repo, operation)
    return paths


def _run_continue(repo: Repo, operation: str) -> str:
    # Use subprocess for all continue operations to ensure reliable execution
    # This avoids GitPython's interactive operation handling issues
    argv = ["git", *DIR_RENAMES, operation, "--continue"]
    # The env's PATH carries repo-controlled hook prefixes: launch the absolute
    # git of the server's own PATH, never a bare ``git`` looked up on them (#388).
    # Fixed argv, no shell, operation validated by git_continue, git pinned.
    result = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
        pin_git_argv(argv),
        cwd=repo.working_dir,
        capture_output=True,
        text=True,
        timeout=60,  # 60 second timeout for continue operations
        # Headless server has no editor; "true" accepts the prepared message as-is.
        # git_env also puts the repo's tool dirs on PATH for the hooks (#389) and
        # keeps SSH_AUTH_SOCK for ssh signing.
        env=git_env(argv, extra={"GIT_EDITOR": "true"}, cwd=repo.working_dir),
    )

    if result.returncode == 0:
        # Success - combine stdout and stderr for complete output
        output = (result.stdout + result.stderr).strip()
        success_msg = f"✅ Successfully continued {operation}"
        if output:
            success_msg += f"\n{output}"
        return success_msg
    return _describe_continue_failure(result, operation, repo.working_dir)


def _continue_run(repo: Repo, operation: str) -> str:
    """Continue; a finished rebase is then checked against the pre-rebase tip."""
    if operation != "rebase":
        return _run_continue(repo, operation)
    return continue_guarded(repo, lambda: _run_continue(repo, operation))


def git_continue(repo: Repo, operation: str) -> str:
    """Continue operations after resolving conflicts

    Uses subprocess instead of GitPython for interactive operations to avoid
    MCP client timeout issues (issue #97). GitPython's handling of interactive
    git operations can trigger client-side AbortError (-32001).
    """
    try:
        valid_operations = ["rebase", "merge", "cherry-pick"]
        if operation not in valid_operations:
            return fail(
                f"❌ Invalid operation '{operation}'. Valid operations: {', '.join(valid_operations)}"
            )

        return gated_call(
            repo,
            lambda: _continue_paths(repo, operation),
            lambda: _continue_run(repo, operation),
        )

    except subprocess.TimeoutExpired:
        return fail(f"❌ {operation} continue operation timed out after 60 seconds")
    except GitCommandError as e:
        return fail(
            f"❌ Continue {operation} failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Continue error: {str(e)}")
