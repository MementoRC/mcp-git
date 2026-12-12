"""Rebase, merge, cherry-pick, abort, and continue operations for MCP Git Server."""

import logging
import subprocess

from ..identity.env_policy import build_child_env
from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..identity.ssh_signing import ssh_signing_format
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure, fail
from ._commit_ops import signing_enforced
from ._gate_git_version import require_gate_git
from ._gpg import resolve_gpg_key
from ._incoming_paths import (
    DIR_RENAMES,
    cherry_pick_paths,
    expand_pick_spec,
    rebase_paths,
    resolve_commit,
    run_replaying,
    sequencer_todo_paths,
)
from ._merge_cmd import git_merge
from ._protected_paths import current_branch_name, gated_call, staged_paths
from ._rebase_postcheck import continue_guarded, pick_guarded, replay_guarded
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = [
    "git_rebase",
    "git_merge",
    "git_cherry_pick",
    "git_abort",
    "git_continue",
]


# Headless server: never let rebase (esp. --root/--rebase-merges) open an editor.
_NON_INTERACTIVE_ENV = {"GIT_SEQUENCE_EDITOR": "true", "GIT_EDITOR": "true"}


def _validate_rebase_params(
    onto: str | None,
    fork_point: str | None,
    branch: str | None,
    target_branch: str | None = None,
    root: bool = False,
) -> str | None:
    """Return an error message for invalid rebase ref parameters, else None."""
    dangerous_chars = [";", "|", "&", "`", "$", "(", ")"]
    for param_name, param_value in [
        ("target_branch", target_branch),
        ("onto", onto),
        ("fork_point", fork_point),
        ("branch", branch),
    ]:
        if param_value and param_value.startswith("-"):
            return fail(
                f"❌ {param_name} must not start with '-': '{param_value}' "
                "would be parsed as a git option"
            )
        if param_value and any(char in param_value for char in dangerous_chars):
            return fail(
                f"❌ Invalid characters detected in {param_name}: '{param_value}'"
            )

    if root:
        if target_branch or onto or fork_point:
            return fail(
                "❌ root cannot be combined with target_branch, onto or fork_point"
            )
        return None
    if not target_branch:
        return fail("❌ target_branch is required unless root=True")
    if onto and not fork_point:
        return fail("❌ --onto requires fork_point (the old base to rebase from)")
    if fork_point and not onto:
        return fail("❌ fork_point requires --onto (the new base to rebase onto)")
    return None


def _branch_exists(repo: Repo, name: str) -> bool:
    """Check local branches and remote refs (full and short names) for name."""
    all_branches = [b.name for b in repo.branches]
    try:
        if repo.remotes:
            for remote in repo.remotes:
                all_branches.extend([ref.name for ref in remote.refs])
                all_branches.extend([ref.name.split("/")[-1] for ref in remote.refs])
    except Exception:
        pass
    return name in all_branches


def _rebase_options(
    repo: Repo,
    root: bool,
    rebase_merges: bool,
    gpg_sign: bool,
    committer_date_is_author_date: bool,
) -> list[str] | str:
    """Option argv for ``git rebase``, or a failure string.

    Signing mirrors git_commit: when the server enforces it every rewritten
    commit is signed with the resolved key, whatever ``gpg_sign`` says.
    ``--root`` adds ``--force-rebase`` so the whole history is really replayed
    (and therefore re-signed) rather than fast-forwarded.
    """
    options: list[str] = []
    if root:
        options.extend(["--root", "--force-rebase"])
    if rebase_merges:
        options.append("--rebase-merges")
    if committer_date_is_author_date:
        options.append("--committer-date-is-author-date")
    if gpg_sign or signing_enforced():
        key, error = resolve_gpg_key(repo, None)
        if error:
            return error
        options.append(f"--gpg-sign={key}")
    return options


def _build_rebase_args(
    target_branch: str | None,
    onto: str | None,
    fork_point: str | None,
    branch: str | None,
    root: bool = False,
) -> list[str | None]:
    """Build the argument list for `git rebase` (after the options)."""
    if root:
        return [branch] if branch else []
    if onto:
        args: list[str | None] = ["--onto", onto, fork_point]
        if branch:
            args.append(branch)
        return args
    if target_branch is None:
        return [branch] if branch else []
    if branch:
        return [target_branch, branch]
    return [target_branch]


def _run_rebase(repo: Repo, args: list[str | None]) -> str:
    argv = [a for a in args if a is not None]
    with repo.git.custom_environment(**_NON_INTERACTIVE_ENV):
        return run_replaying(repo, "rebase", *argv)


def _rebase_target(
    root: bool, onto: str | None, fork_point: str | None, target_branch: str | None
) -> str:
    if root:
        return "--root"
    if onto:
        return f"--onto {onto} (from {fork_point})"
    return f"onto {target_branch}"


def _resolve_rebase_refs(
    repo: Repo,
    target_branch: str | None,
    onto: str | None,
    fork_point: str | None,
    root: bool,
) -> tuple[str | None, str | None, str | None]:
    """Resolve target_branch/onto/fork_point once; those SHAs are checked and rebased."""
    target = None
    if target_branch and not onto and not root:
        target = resolve_commit(repo, target_branch)
    return (
        target,
        resolve_commit(repo, onto) if onto else None,
        resolve_commit(repo, fork_point) if fork_point else None,
    )


def _branch_tip(repo: Repo, branch: str) -> str:
    """SHA of ``refs/heads/<branch>``; a same-named tag makes the name ambiguous."""
    tip = resolve_commit(repo, f"refs/heads/{branch}")
    if any(tag.name == branch for tag in repo.tags):
        raise ValueError(f"'{branch}' names both a branch and a tag; refusing")
    return tip


def _rebase_unmoved(
    repo: Repo,
    branch: str | None,
    tip: str,
    args: list[str | None],
    current: str | None = None,
) -> str:
    """Rebase only if ``branch`` (or HEAD) still points at the checked *tip*.

    Runs inside ``gated_call``'s repository lock, so a branch moved between the
    check and here is refused, and no mcp-git call can move it until git runs.
    Without *branch* the rebase acts on whatever is checked out, so a different
    branch checked out at the same commit (*current* is the checked one) is
    refused as well.
    """
    if branch is None and current is not None:
        on = current_branch_name(repo)
        if on != current:
            return IdentityRefused(
                PROTECTED_PATH_REFUSED,
                None,
                None,
                f"the checked-out branch changed after the protected-path check "
                f"(checked '{current}', now '{on or 'detached HEAD'}'); refusing "
                "the rebase. Retry it.",
            ).as_failure()
    name = branch or "HEAD"
    try:
        now = _branch_tip(repo, branch) if branch else resolve_commit(repo, "HEAD")
    except ValueError as exc:
        now = f"unresolvable ({exc})"
    if now != tip:
        return IdentityRefused(
            PROTECTED_PATH_REFUSED,
            None,
            None,
            f"'{name}' moved after the protected-path check (checked {tip[:12]}, "
            f"now {now[:12]}); refusing the rebase. Retry it.",
        ).as_failure()
    return _run_rebase(repo, args)


def git_rebase(
    repo: Repo,
    target_branch: str | None = None,
    onto: str | None = None,
    fork_point: str | None = None,
    branch: str | None = None,
    root: bool = False,
    rebase_merges: bool = False,
    gpg_sign: bool = False,
    committer_date_is_author_date: bool = False,
) -> str:
    """Rebase current branch onto target branch (always non-interactive).

    Supports --onto for rebasing between bases:
        git rebase --onto <new_base> <old_fork_point> [<branch>]
    ``root=True`` replays the whole history (``--root``) and excludes
    target_branch/onto/fork_point. No ``--exec`` is exposed.
    """
    try:
        invalid = _validate_rebase_params(onto, fork_point, branch, target_branch, root)
        if invalid:
            return invalid

        # Get current branch for success message
        current_branch = repo.active_branch.name

        # Check if target branch exists (only when not using --onto/--root)
        if target_branch and not onto and not _branch_exists(repo, target_branch):
            return fail(f"❌ Target branch '{target_branch}' not found")

        options = _rebase_options(
            repo, root, rebase_merges, gpg_sign, committer_date_is_author_date
        )
        if isinstance(options, str):
            return options
        target_sha, onto_sha, fork_sha = _resolve_rebase_refs(
            repo, target_branch, onto, fork_point, root
        )
        args = [
            *options,
            *_build_rebase_args(target_sha, onto_sha, fork_sha, branch, root),
        ]
        upstream = fork_sha if onto else target_sha
        new_base = onto_sha or target_sha
        # The checked tip is the SHA of ``branch`` (or HEAD) resolved now. ``branch``
        # is passed by NAME (a SHA would detach HEAD), so it is re-verified inside
        # the gate lock just before git runs (_rebase_unmoved).
        tip = _branch_tip(repo, branch) if branch else resolve_commit(repo, "HEAD")
        result = gated_call(
            repo,
            lambda: rebase_paths(repo, upstream, tip, root, new_base),
            lambda: replay_guarded(
                repo,
                tip,
                f"refs/heads/{branch or current_branch}",
                "rebase",
                lambda: _rebase_unmoved(repo, branch, tip, args, current_branch),
            ),
        )
        if isinstance(result, ToolFailure):
            return result

        rebase_branch = branch or current_branch
        what = _rebase_target(root, onto, fork_point, target_branch)
        return f"✅ Successfully rebased {rebase_branch} {what}\n{result}"

    except ValueError as e:  # a ref that does not resolve to a commit
        return fail(f"❌ Rebase failed: {e}")
    except GitCommandError as e:
        error_text = clean_git_error_text(e.stderr, "stderr")
        if "conflict" in error_text.lower():
            return fail(
                "❌ Rebase failed due to conflicts. Resolve conflicts and run 'git rebase --continue'"
            )
        else:
            return fail(f"❌ Rebase failed: {error_text}")
    except Exception as e:
        return fail(f"❌ Rebase error: {str(e)}")


def _cherry_pick_options(
    repo: Repo, no_commit: bool, gpg_sign: bool, mainline: int | None
) -> list[str] | str:
    """Option argv for ``git cherry-pick``, or a failure string.

    Mirrors git_commit: when the server enforces signing every created commit
    is signed with the resolved key, whatever ``gpg_sign`` says. ``--no-commit``
    creates no commit, so nothing is signed then.
    """
    if mainline is not None and mainline < 1:
        return fail("❌ mainline must be a positive parent number (>= 1)")
    options: list[str] = []
    if no_commit:
        options.append("--no-commit")
    elif gpg_sign or signing_enforced():
        key, error = resolve_gpg_key(repo, None)
        if error:
            return error
        options.append(f"--gpg-sign={key}")
    if mainline is not None:
        options.extend(["--mainline", str(mainline)])
    return options


def git_cherry_pick(
    repo: Repo,
    commit_hash: str,
    no_commit: bool = False,
    gpg_sign: bool = False,
    mainline: int | None = None,
) -> str:
    """Cherry-pick commits (signed when signing is enforced; ``mainline`` = ``-m``)."""
    try:
        options = _cherry_pick_options(repo, no_commit, gpg_sign, mainline)
        if isinstance(options, str):
            return options
        # Resolve once: the SHAs checked are the SHAs picked (oldest first).
        shas = expand_pick_spec(repo, commit_hash)

        def pick() -> str:
            return run_replaying(repo, "cherry-pick", *options, *shas)

        result = gated_call(
            repo,
            lambda: cherry_pick_paths(repo, shas, mainline),
            pick if no_commit else lambda: pick_guarded(repo, pick),
        )
        if isinstance(result, ToolFailure):
            return result

        action = "staged" if no_commit else "cherry-picked"
        return f"✅ Successfully {action} commit {commit_hash[:8]}\n{result}"

    except GitCommandError as e:
        error_text = clean_git_error_text(e.stderr, "stderr")
        if "conflict" in error_text.lower():
            return fail(
                "❌ Cherry-pick failed due to conflicts. Resolve conflicts and continue"
            )
        else:
            return fail(f"❌ Cherry-pick failed: {error_text}")
    except Exception as e:
        return fail(f"❌ Cherry-pick error: {str(e)}")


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
    result: subprocess.CompletedProcess[str], operation: str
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
    elif "conflicts" in error_output.lower():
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
    result = subprocess.run(
        ["git", *DIR_RENAMES, operation, "--continue"],
        cwd=repo.working_dir,
        capture_output=True,
        text=True,
        timeout=60,  # 60 second timeout for continue operations
        # Headless server has no editor; "true" accepts the prepared message as-is
        env=build_child_env(
            signing=ssh_signing_format(repo.working_dir),
            extra={"GIT_EDITOR": "true"},
        ),
    )

    if result.returncode == 0:
        # Success - combine stdout and stderr for complete output
        output = (result.stdout + result.stderr).strip()
        success_msg = f"✅ Successfully continued {operation}"
        if output:
            success_msg += f"\n{output}"
        return success_msg
    return _describe_continue_failure(result, operation)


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
