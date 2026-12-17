"""Push operation (authentication, force controls, delete/refspec) for MCP Git Server."""

import logging
import re
import subprocess

from ..identity.refusal import IdentityRefused
from ..utils.credential_helpers import credential_hint
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._git_env import git_env
from ._git_exe import git_executable
from ._operand_guard import refuse_option_like
from ._push_auth import (
    PushAuth,
    configured_push_url,
    is_github_https,
    refuse_ungranted_push,
    run_push,
)
from ._push_guard import refuse_protected_push
from ._transport_auth import push_transport_auth
from .error_text import clean_git_error_text
from .hook_env import (
    is_missing_tool_failure,
    missing_tool_failure,
    repo_hook_prefixes,
)

logger = logging.getLogger(__name__)

PUSH_OPERATION_TIMEOUT = 300  # seconds (5 minutes) for push operations

__all__ = ["git_push"]

_DRY_RUN_SUFFIX = " (dry-run; no remote state modified)"
_AUTH_HELP = (
    "Authentication failed. Configure GITHUB_TOKEN environment variable "
    "or GitHub CLI authentication (gh auth login)\n"
)
_PERMISSION_DENIED = fail("❌ Permission denied. Check repository access permissions")


def _http_status(code: int) -> re.Pattern[str]:
    """Match ``code`` only as an HTTP status in git output.

    Bare substring matching misread any path or ref containing the digits
    (a ``pytest-401`` temp dir in the remote URL) as an auth failure.
    """
    return re.compile(rf"(?:error:?|HTTP(?:/[\d.]+)?)\s*{code}(?!\d)", re.IGNORECASE)


_HTTP_401 = _http_status(401)
_HTTP_403 = _http_status(403)


def _lease_flag(expect: str | None, refname: str | None) -> str:
    """Build the --force-with-lease flag.

    ``expect`` is "<refname>:<sha>" or a bare "<sha>"; a bare SHA takes its
    refname from ``refname`` (the branch, or the refspec destination).
    """
    if not expect:
        return "--force-with-lease"
    if ":" in expect:
        return f"--force-with-lease={expect}"
    return f"--force-with-lease={refname}:{expect}"


def _push_rejected_message(force: bool, force_with_lease: bool) -> str:
    """Explain a non-fast-forward rejection in terms of what was requested.

    Recommending the force flags only helps when none were supplied. When they
    were, repeating them reads as caller error and hides the real cause (#237).
    """
    if force_with_lease:
        return fail(
            "❌ Push rejected (non-fast-forward) even though force_with_lease=True. "
            "The lease was refused because the remote ref moved since your last "
            "fetch. Fetch and re-inspect the remote tip, then retry — passing "
            "force_with_lease_expect='<refname>:<sha>' to name the commit you "
            "intend to replace."
        )
    if force:
        return fail(
            "❌ Push rejected (non-fast-forward) even though force=True. "
            "The remote refused the forced update; this is usually branch "
            "protection or receive.denyNonFastForwards on the server, not a "
            "local problem."
        )
    return fail(
        "❌ Push rejected (non-fast-forward). "
        "Use force_with_lease=True (safe) or force=True (unconditional)"
    )


def _validate_force_args(
    force: bool, force_with_lease: bool, force_with_lease_expect: str | None
) -> str | None:
    """Validate force-push parameter combinations (issue #161)."""
    if force and force_with_lease:
        return fail(
            "❌ force and force_with_lease are mutually exclusive. "
            "Prefer force_with_lease for safety."
        )
    if force_with_lease_expect is not None and not force_with_lease:
        return fail("❌ force_with_lease_expect requires force_with_lease=True")
    return None


def _validate_delete_args(
    branch: str | None,
    force: bool,
    force_with_lease: bool,
    force_if_includes: bool,
    set_upstream: bool,
    refspec: str | None,
) -> str | None:
    """Validate delete combinations (issue #173)."""
    if not branch:
        return fail("❌ delete=True requires branch to be set")
    if force or force_with_lease or force_if_includes:
        return fail(
            "❌ delete=True cannot be combined with force/force_with_lease/force_if_includes"
        )
    if set_upstream:
        return fail("❌ delete=True cannot be combined with set_upstream")
    if refspec is not None:
        return fail("❌ delete=True cannot be combined with refspec")
    return None


def _validate_refspec_args(branch: str | None, set_upstream: bool) -> str | None:
    """Validate refspec combinations (issue #173)."""
    if branch is not None:
        return fail("❌ refspec cannot be combined with branch")
    if set_upstream:
        return fail("❌ refspec cannot be combined with set_upstream")
    return None


def _validate_push_args(
    branch: str | None,
    set_upstream: bool,
    force: bool,
    force_with_lease: bool,
    force_with_lease_expect: str | None,
    force_if_includes: bool,
    delete: bool,
    refspec: str | None,
) -> str | None:
    """Return the first validation error for the option combination, if any."""
    error = _validate_force_args(force, force_with_lease, force_with_lease_expect)
    if error is None and delete:
        error = _validate_delete_args(
            branch, force, force_with_lease, force_if_includes, set_upstream, refspec
        )
    if error is None and refspec is not None:
        error = _validate_refspec_args(branch, set_upstream)
    return error


def _refuse_option_like_operands(
    remote: str,
    branch: str | None,
    refspec: str | None,
    lease_expect: str | None = None,
) -> None:
    """Refuse a remote, branch, refspec or lease that git would read as an option."""
    refuse_option_like("remote", remote)
    refuse_option_like("branch", branch)
    refuse_option_like("refspec", refspec)
    refuse_option_like("force_with_lease_expect", lease_expect)


def _push_refspec(
    repo: Repo,
    remote: str,
    refspec: str,
    force: bool,
    force_with_lease: bool,
    force_with_lease_expect: str | None,
    force_if_includes: bool,
    dry_run: bool,
    auth: PushAuth | None,
) -> str:
    """Push a raw refspec."""
    # branch is None here, so a bare-SHA lease takes its refname from
    # the refspec destination ("src:dst" -> "dst"; "dst" -> "dst").
    dst = refspec.split(":", 1)[1] if ":" in refspec else refspec
    force_args: list[str] = []
    if force:
        force_args.append("--force")
    elif force_with_lease:
        force_args.append(_lease_flag(force_with_lease_expect, dst))
    if force_if_includes:
        force_args.append("--force-if-includes")
    extra = ["--dry-run"] if dry_run else []
    run_push(repo, [*force_args, remote, refspec, *extra], auth)
    suffix = _DRY_RUN_SUFFIX if dry_run else ""
    return (
        f"✅ Successfully pushed refspec '{refspec}' to {remote}{suffix}"
        + _auth_note(auth)
    )


def _push_delete(
    repo: Repo, remote: str, branch: str | None, dry_run: bool, auth: PushAuth | None
) -> str:
    """Delete a remote branch."""
    extra = ["--dry-run"] if dry_run else []
    run_push(repo, [remote, "--delete", str(branch), *extra], auth)
    suffix = _DRY_RUN_SUFFIX if dry_run else ""
    return (
        f"✅ Successfully deleted remote branch '{branch}' from {remote}{suffix}"
        + _auth_note(auth)
    )


def _auth_note(auth: PushAuth | None) -> str:
    return auth.success_note() if auth else ""


def _with_hint(message: str, error_text: str, url: str, repo: Repo) -> str:
    """Append the credential-helper hint (#303) to a failure, keeping it a failure."""
    cwd = repo.working_dir if isinstance(repo.working_dir, str) else None
    hint = credential_hint(error_text, url, cwd)
    return fail(message + hint) if hint else message


def _build_push_args(
    remote: str,
    branch: str | None,
    set_upstream: bool,
    force: bool,
    force_with_lease: bool,
    force_with_lease_expect: str | None,
    force_if_includes: bool,
    dry_run: bool,
) -> list[str]:
    """Build the git push argument list for a plain branch push."""
    push_args = [remote]
    if branch:
        push_args.append(branch)

    if set_upstream:
        push_args.insert(0, "--set-upstream")
    if force:
        push_args.insert(0, "--force")
    elif force_with_lease:
        push_args.insert(0, _lease_flag(force_with_lease_expect, branch))
    if force_if_includes:
        # Compatible with --force-with-lease; harmless without it on git 2.30+.
        push_args.insert(0, "--force-if-includes")
    if dry_run:
        push_args.append("--dry-run")
    return push_args


def _success_message(
    branch: str | None, remote: str, set_upstream: bool, dry_run: bool
) -> str:
    """Build the success message for a plain branch push."""
    success_msg = f"✅ Successfully pushed {branch} to {remote}"
    if set_upstream:
        success_msg += " (set upstream tracking)"
    if dry_run:
        success_msg += _DRY_RUN_SUFFIX
    return success_msg


def _hook_missing_tool(repo: Repo, error_text: str) -> str | None:
    """HOOK_ENV_MISSING_TOOL failure when a pre-push hook lacks a tool (#388)."""
    if not is_missing_tool_failure(error_text):
        return None
    return missing_tool_failure(error_text, repo_hook_prefixes(repo.working_dir))


def _system_git_failure(error_output: str, force: bool, force_with_lease: bool) -> str:
    """Render a failed system-git push."""
    if "Authentication failed" in error_output or _HTTP_401.search(error_output):
        return fail(f"❌ {_AUTH_HELP}🔍 System git error: {error_output}")
    if _HTTP_403.search(error_output) or "Permission denied" in error_output:
        return _PERMISSION_DENIED
    if "non-fast-forward" in error_output:
        return _push_rejected_message(force, force_with_lease)
    return fail(f"❌ Push failed: {error_output}")


def _push_with_system_git(
    repo: Repo,
    url: str,
    push_args: list[str],
    success_msg: str,
    force: bool,
    force_with_lease: bool,
) -> str:
    """Fallback to system git with credential helpers (never under identity/strict)."""
    refuse_ungranted_push(url)
    logger.debug("🔍 DEBUG: NO TOKEN FOUND - falling back to system git")
    logger.info("No GitHub token available, falling back to system git authentication")
    try:
        cmd = [git_executable(), "push"]  # never looked up on the hook PATH
        cmd.extend(push_args)
        logger.debug(f"🔍 DEBUG: System git command: {' '.join(cmd)}")
        logger.debug(f"🔍 DEBUG: Working directory: {repo.working_dir}")

        result = subprocess.run(
            cmd,
            cwd=repo.working_dir,
            capture_output=True,
            text=True,
            timeout=PUSH_OPERATION_TIMEOUT,
            env=git_env(cmd, cwd=repo.working_dir),
        )

        logger.debug(f"🔍 DEBUG: System git return code: {result.returncode}")
        logger.debug(f"🔍 DEBUG: System git stdout: {result.stdout}")
        logger.debug(f"🔍 DEBUG: System git stderr: {result.stderr}")

        if result.returncode == 0:
            return success_msg + "\n🔐 Used system git authentication"
        error_output = result.stderr.strip()
        if missing := _hook_missing_tool(repo, error_output):
            return missing
        failure = _system_git_failure(error_output, force, force_with_lease)
        return _with_hint(failure, error_output, url, repo)
    except subprocess.TimeoutExpired:
        return fail(
            "❌ Push operation timed out. Check network connection and repository access"
        )
    except Exception as e:
        return fail(f"❌ System git push failed: {str(e)}")


def _push_regular(
    repo: Repo,
    url: str,
    push_args: list[str],
    success_msg: str,
    force: bool,
    force_with_lease: bool,
) -> str:
    """Regular push (SSH or non-GitHub remotes; never under identity/strict)."""
    refuse_ungranted_push(url)
    try:
        repo.git.push(*push_args)
        return success_msg
    except GitCommandError as e:
        error_text = clean_git_error_text(e.stderr, "stderr")
        if missing := _hook_missing_tool(repo, error_text):
            return missing
        if "non-fast-forward" in error_text:
            return _push_rejected_message(force, force_with_lease)
        failure = fail(f"❌ Push failed (exit {e.status}): {error_text}")
        return _with_hint(failure, error_text, url, repo)


def _outer_git_error(
    error_text: str,
    status: int | str | None,
    force: bool,
    force_with_lease: bool,
) -> str:
    """Render a GitCommandError that escaped the inner push paths."""
    if "Authentication failed" in error_text or _HTTP_401.search(error_text):
        return fail(f"❌ {_AUTH_HELP}🔍 Outer GitPython error: {error_text}")
    if _HTTP_403.search(error_text):
        return _PERMISSION_DENIED
    if "non-fast-forward" in error_text:
        return _push_rejected_message(force, force_with_lease)
    return fail(f"❌ Push failed (exit {status}): {error_text}")


def _outer_failure(
    repo: Repo,
    error_text: str,
    status: int | str | None,
    url: str,
    force: bool,
    force_with_lease: bool,
) -> str:
    """Failure for a GitCommandError that escaped the inner push paths."""
    if missing := _hook_missing_tool(repo, error_text):
        return missing
    failure = _outer_git_error(error_text, status, force, force_with_lease)
    return _with_hint(failure, error_text, url, repo)


def _active_branch(repo: Repo) -> str | None:
    try:
        return repo.active_branch.name
    except TypeError:  # Detached HEAD or no commits
        return None


def _push_branch(
    repo: Repo,
    url: str,
    auth: PushAuth | None,
    push_args: list[str],
    success_msg: str,
    force: bool,
    force_with_lease: bool,
) -> str:
    """Push a branch: server token, else system git (GitHub HTTPS), else plain."""
    if auth is not None:
        logger.debug("🔍 DEBUG: Token found, proceeding with authenticated push")
        run_push(repo, push_args, auth)
        return success_msg + auth.success_note()
    if is_github_https(url):
        return _push_with_system_git(
            repo, url, push_args, success_msg, force, force_with_lease
        )
    return _push_regular(repo, url, push_args, success_msg, force, force_with_lease)


def git_push(
    repo: Repo,
    remote: str = "origin",
    branch: str | None = None,
    set_upstream: bool = False,
    force: bool = False,
    force_with_lease: bool = False,
    force_with_lease_expect: str | None = None,
    force_if_includes: bool = False,
    delete: bool = False,
    refspec: str | None = None,
    dry_run: bool = False,
) -> str:
    """Push with comprehensive authentication including fallback to system git credentials.

    Force-push controls (issue #161):
      - ``force``: maps to ``--force`` (unconditional overwrite — dangerous).
      - ``force_with_lease``: maps to ``--force-with-lease`` (refuses if remote
        ref moved since last fetch — the safe force-push).
      - ``force_with_lease_expect``: ``<refname>:<sha>`` or ``<sha>``. When only
        a SHA is given, the refname is derived from ``branch``. Requires
        ``force_with_lease=True``.
      - ``force_if_includes``: maps to ``--force-if-includes`` (git 2.30+).
        Composes with ``--force-with-lease`` to also detect rebase-on-stale-base.

    ``force`` and ``force_with_lease`` are mutually exclusive.

    Delete / refspec controls (issue #173):
      - ``delete``: maps to ``--delete <branch>`` (delete remote branch).
        Requires ``branch``; mutually exclusive with force/refspec.
      - ``refspec``: raw push refspec (e.g. ``src:dst`` or ``:branch``).
        Mutually exclusive with ``branch``/``delete``. The force controls
        above (``force``, ``force_with_lease``, ``force_if_includes``) DO
        apply to the refspec form; a bare-SHA ``force_with_lease_expect``
        derives its refname from the refspec destination (``src:dst`` -> the
        ``dst`` side; a bare ``dst`` refspec -> itself).

    Dry-run control (issue #176):
      - ``dry_run``: maps to ``--dry-run``. Compatible with all push modes.
        When True, git reports what would be pushed without modifying remote state.
    """
    url = ""
    try:
        error = _validate_push_args(
            branch,
            set_upstream,
            force,
            force_with_lease,
            force_with_lease_expect,
            force_if_includes,
            delete,
            refspec,
        )
        if error is not None:
            return error

        if refspec is None and not branch:
            branch = _active_branch(repo)
            if branch is None:
                return fail("❌ No active branch found and no branch specified")
        # Before any transport (token, system git, plain): nobody pushes to
        # main/development, whatever the identity or force flags.
        refuse_protected_push(branch, refspec, lambda: _active_branch(repo), remote)
        _refuse_option_like_operands(remote, branch, refspec, force_with_lease_expect)

        url = configured_push_url(repo, remote)
        auth = push_transport_auth(repo, remote, url)
        if auth is None and (refspec is not None or delete):
            refuse_ungranted_push(url)  # raw refspec/delete never use ambient creds
        if refspec is not None:
            return _push_refspec(
                repo,
                remote,
                refspec,
                force,
                force_with_lease,
                force_with_lease_expect,
                force_if_includes,
                dry_run,
                auth,
            )
        if delete:
            return _push_delete(repo, remote, branch, dry_run, auth)

        push_args = _build_push_args(
            remote,
            branch,
            set_upstream,
            force,
            force_with_lease,
            force_with_lease_expect,
            force_if_includes,
            dry_run,
        )
        success_msg = _success_message(branch, remote, set_upstream, dry_run)
        return _push_branch(
            repo, url, auth, push_args, success_msg, force, force_with_lease
        )

    except GitCommandError as e:
        error_text = clean_git_error_text(e.stderr, "stderr")
        return _outer_failure(repo, error_text, e.status, url, force, force_with_lease)
    except IdentityRefused as refusal:
        return refusal.as_failure()
    except Exception as e:
        return fail(f"❌ Push error: {str(e)}")
