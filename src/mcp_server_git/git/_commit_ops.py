"""Commit, status, log, show, and blame operations for MCP Git Server."""

import logging
import re
import subprocess
from pathlib import Path

from ..identity import IdentityError, RepoIdentity, identity_for_repo
from ..identity.env_policy import build_child_env
from ..identity.ssh_signing import ssh_signing_format
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._commit_options import commit_option_args
from ._commit_runner import (
    CommitProcessResult,
    CommitTimeoutError,
    run_commit_process,
)
from ._commit_snapshot import snapshot_commit
from ._gpg import resolve_gpg_key
from ._lock_retry import READ_ONLY_ENV
from ._no_verify_guard import no_verify_refusal
from ._operand_guard import option_like
from .error_text import clean_git_error_text
from .hook_env import (
    hook_path_env,
    hook_path_prefixes,
    is_missing_tool_failure,
    missing_tool_failure,
    missing_tool_output,
)

logger = logging.getLogger(__name__)

# Signature-aware pretty format used when show_signature=True (issue #196).
# %G? = signature validity code (G/B/U/X/Y/R/E/N), %GK = key id, %GS = signer.
SIGNATURE_LOG_FORMAT = "%h %G? %GK %GS %s"

__all__ = [
    "git_status",
    "git_commit",
    "git_log",
    "git_show",
    "git_blame",
    "git_reflog",
]


def git_status(repo: Repo, porcelain: bool = False) -> str:
    """Get repository status in either human-readable or machine-readable format.

    Args:
        repo: Git repository object
        porcelain: If True, return porcelain (machine-readable) format

    Returns:
        Status output string
    """
    if porcelain:
        return repo.git.status("--porcelain", env=READ_ONLY_ENV)
    return repo.git.status(env=READ_ONLY_ENV)


def git_commit(
    repo: Repo,
    message: str | None = None,
    amend: bool = False,  # If True, amend the most recent commit instead of creating new one
    gpg_sign: bool = False,
    gpg_key_id: str | None = None,
    allow_empty: bool = False,
    author: str | None = None,
    date: str | None = None,
    reuse_message_from: str | None = None,
    no_verify: bool = False,
) -> str:
    """Commit staged changes (index.lock retry is handled by wrap_repo_op).

    ``author`` ("Name <email>"), ``date`` (author date, ISO 8601) and
    ``reuse_message_from`` (commit ref, ``-C``) preserve metadata when
    rebuilding history. ``no_verify`` skips hooks (``--no-verify``, optionally
    branch-restricted). Signing is enforced regardless of these.
    """
    option_args, option_error = commit_option_args(
        message, author, date, reuse_message_from
    )
    if option_error:
        return option_error
    return snapshot_commit(
        repo,
        amend,
        lambda env: _git_commit_once(
            repo, option_args, amend, gpg_sign, gpg_key_id, allow_empty, no_verify, env
        ),
    )


# GPG signing is forced for every commit (SECURITY REQUIREMENT).
_FORCE_GPG = True


def signing_enforced() -> bool:
    """True when the server config forces GPG signing of every commit."""
    return _FORCE_GPG


def _require_gpg() -> str | None:
    """Defense-in-depth: failure message if unsigned commits were enabled."""
    if _FORCE_GPG:
        return None
    return fail(
        "❌ SECURITY VIOLATION: Unsigned commits are not allowed by MCP Git Server"
    )


def _build_commit_cmd(
    option_args: list[str],
    amend: bool,
    allow_empty: bool,
    key_id: str | None,
    no_verify: bool = False,
) -> list[str]:
    """argv for a GPG-signed ``git commit`` (``--no-verify`` never drops signing)."""
    cmd = ["git", "commit"]
    if amend:
        cmd.append("--amend")
    if allow_empty:
        cmd.append("--allow-empty")
    if no_verify:
        cmd.append("--no-verify")
    cmd.append(f"--gpg-sign={key_id}")
    cmd.extend(option_args)
    return cmd


def _commit_success_message(
    repo: Repo,
    amend: bool,
    key_id: str | None,
    *,
    security_enforced: bool,
    no_verify: bool = False,
    identity_name: str | None = None,
) -> str:
    """Success report including the new HEAD hash (or 'unknown')."""
    hash_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo.working_dir,
        capture_output=True,
        text=True,
        env=build_child_env(signing=ssh_signing_format(repo.working_dir)),
    )
    commit_hash = (
        hash_result.stdout.strip()[:8] if hash_result.returncode == 0 else "unknown"
    )
    action = "amended" if amend else "created"
    msg = f"✅ Commit {commit_hash} {action} with VERIFIED GPG signature"
    if security_enforced:
        msg += "\n🔒 Security configuration enforced"
    msg += f"\n🔒 Enforced GPG signing with key {key_id}"
    if identity_name:
        msg += f"\nidentity: {identity_name}"
    msg += "\n⚠️  MCP Git Server used - no fallback to system git commands"
    if no_verify:
        msg += "\n⚠️  no_verify=true: pre-commit and commit-msg hooks were skipped"
    return msg


_SIGNING_FAILURE = re.compile(
    r"gpg failed to sign|failed to sign|gpg:|signing failed"
    r"|secret key not available|no secret key",
    re.IGNORECASE,
)


def _commit_failure_hint(stderr: str, no_verify: bool) -> str:
    """Suffix for a failed commit: GPG only for signing errors, else a hook hint."""
    if _SIGNING_FAILURE.search(stderr):
        return "\n🔒 GPG signing was enforced but failed"
    if not no_verify:
        return (
            "\n🪝 A pre-commit or commit-msg hook may have rejected the commit "
            "(see output above)"
        )
    return ""


def _hook_prefixes(repo: Repo) -> list[str]:
    """PATH prefixes for hooks, also looking in the main worktree (#388).

    The common dir's parent is the main worktree only for a standard ``.git``
    dir; a separate git dir (``--separate-git-dir``, bare repo, submodule
    ``.git/modules/x``) has no derivable main worktree, so the fallback is
    skipped rather than guessed.
    """
    main_root = None
    common = Path(repo.common_dir)
    if common.name == ".git":
        main_root = common.parent
    return hook_path_prefixes(repo.working_dir, main_root)


def _commit_failure(
    result: CommitProcessResult, no_verify: bool, prefixes: list[str]
) -> str:
    """Failure message: missing hook tool, else signing/hook hint."""
    output = f"{result.stderr}\n{result.stdout}"
    if (
        not no_verify
        and not _SIGNING_FAILURE.search(output)
        and is_missing_tool_failure(output)
    ):
        detail = missing_tool_output(result.stderr, result.stdout)
        return missing_tool_failure(detail, prefixes)
    hint = _commit_failure_hint(result.stderr, no_verify)
    return fail(f"❌ Commit failed: {result.stderr}{hint}")


_REQUIRED_IDENTITY_FIELDS = ("gpg_key", "author_name", "author_email")


def _validated_identity(repo: Repo) -> RepoIdentity | None:
    """Mapped identity for the repo; it must never commit with the owner's key."""
    identity = identity_for_repo(repo)
    if identity is None:
        return None
    for name in _REQUIRED_IDENTITY_FIELDS:
        if not getattr(identity, name):
            raise IdentityError(f"identity '{identity.name}': missing {name}")
    return identity


def _git_commit_once(
    repo: Repo,
    option_args: list[str],
    amend: bool,
    gpg_sign: bool,
    gpg_key_id: str | None,
    allow_empty: bool,
    no_verify: bool = False,
    index_env: dict[str, str] | None = None,
) -> str:
    """Commit staged changes with optional amend, GPG signing and automatic security enforcement

    ``index_env`` (``GIT_INDEX_FILE``) points the commit at the checked snapshot.
    """
    if no_verify and (refusal := no_verify_refusal(repo)):
        return refusal
    try:
        # Import security functions locally to avoid circular imports
        from .security import enforce_secure_git_config

        # 🔒 SECURITY: Enforce secure configuration before committing
        identity = _validated_identity(repo)
        security_result = enforce_secure_git_config(
            repo, strict_mode=True, identity_active=identity is not None
        )
        security_enforced = "✅" in security_result
        if identity is not None:
            logger.info("Commit using identity %s", identity.name)

        # Get GPG key from parameters, identity, environment, or git config
        # (GPG signing is forced for every commit - SECURITY REQUIREMENT)
        force_key_id, gpg_error = resolve_gpg_key(
            repo, gpg_key_id, identity.gpg_key if identity else None
        )
        if gpg_error:
            return gpg_error
        violation = _require_gpg()
        if violation:
            return violation

        cmd = _build_commit_cmd(
            option_args, amend, allow_empty, force_key_id, no_verify
        )
        prefixes = _hook_prefixes(repo)
        extra_env = {
            **(identity.commit_env() if identity else {}),
            **(index_env or {}),
            **hook_path_env(prefixes),
        }
        try:
            result = run_commit_process(cmd, repo.working_dir, extra_env or None)
        except CommitTimeoutError as timeout_err:
            return fail(
                f"❌ Commit failed: {timeout_err}\n"
                "🔒 The commit process group was terminated "
                "(a GPG pinentry or hook may be blocking)"
            )
        if result.returncode != 0:
            return _commit_failure(result, no_verify, prefixes)
        return _commit_success_message(
            repo,
            amend,
            force_key_id,
            security_enforced=security_enforced,
            no_verify=no_verify,
            identity_name=identity.name if identity else None,
        )

    except IdentityError as e:
        return fail(f"❌ Commit refused: {e}")
    except GitCommandError as e:
        return fail(
            f"❌ Commit failed: {clean_git_error_text(e.stderr, 'stderr')}\n"
            "🔒 Security enforcement may have prevented insecure operation"
        )
    except Exception as e:
        return fail(
            f"❌ Commit error: {str(e)}\n🔒 Verify repository security configuration"
        )


def _log_format_args(
    oneline: bool, format_str: str | None, show_signature: bool
) -> list[str]:
    """Formatting options.

    show_signature wins over oneline (one ``hash status key signer subject``
    line per commit); otherwise oneline beats format_str.
    """
    if show_signature and (oneline or not format_str):
        return ["--pretty=format:" + SIGNATURE_LOG_FORMAT]
    if oneline:
        return ["--oneline"]
    if format_str:
        return ["--pretty=format:" + format_str]
    return []


def _log_filter_args(
    since: str | None, until: str | None, author: str | None, grep: str | None
) -> list[str]:
    """Date, author and message filters."""
    args: list[str] = []
    for flag, value in (
        ("--since", since),
        ("--until", until),
        ("--author", author),
        ("--grep", grep),
    ):
        if value:
            args.extend([flag, value])
    return args


def _log_pickaxe_args(
    search_content: str | None,
    search_content_regex: str | None,
    search_content_all: bool,
) -> list[str]:
    """Pickaxe content search arguments.

    Passed as a single argv token (f"-S{value}" / f"-G{value}") rather than
    two separate tokens so a search string starting with a dash (e.g. "-x")
    lands inside the token instead of being parsed as its own flag.

    search_content/search_content_regex are NOT run through
    validate_ref/DANGEROUS_CHARS: unlike a ref, search content legitimately
    contains shell metacharacters ($ ( ) | ; &) - searching a codebase for
    "$(" or "a|b" is exactly the intended use case. These args go to
    repo.git.log(*args) via GitPython, which execs git directly and never
    invokes a shell, so there is no injection path to guard against here.
    """
    args: list[str] = []
    if search_content:
        args.append(f"-S{search_content}")
    elif search_content_regex:
        args.append(f"-G{search_content_regex}")
    if search_content_all and (search_content or search_content_regex):
        args.append("--pickaxe-all")
    return args


def _log_tail_args(
    merges: bool | None, reverse: bool, files: list[str] | None
) -> list[str]:
    """Merge filter, ordering, and file paths (which must come after --)."""
    args: list[str] = []
    if merges is True:
        args.append("--merges")
    elif merges is False:
        args.append("--no-merges")
    if reverse:
        args.append("--reverse")
    if files:
        args.append("--")
        args.extend(files)
    return args


def git_log(
    repo: Repo,
    max_count: int = 10,
    oneline: bool = False,
    graph: bool = False,
    format_str: str | None = None,  # Renamed from 'format'
    show_signature: bool = False,
    since: str | None = None,
    until: str | None = None,
    author: str | None = None,
    grep: str | None = None,
    search_content: str | None = None,
    search_content_regex: str | None = None,
    search_content_all: bool = False,
    files: list[str] | None = None,
    branch: str | None = None,
    reverse: bool = False,
    merges: bool | None = None,
) -> str:
    """Get commit history with advanced filtering and formatting options

    Args:
        repo: Git repository object
        max_count: Maximum number of commits to show (default: 10)
        oneline: Compact "hash message" format (equivalent to --oneline)
        graph: Show merge graph (--graph)
        format_str: Custom format string (e.g., "%h - %s (%an)")
        show_signature: Emit "hash status key signer subject" per commit via
            %G? / %GK / %GS (also with `oneline`). Ignored only when a custom
            `format_str` is given without `oneline`.
        since: Date filter - commits after this date (e.g., "2024-01-01", "1 week ago")
        until: Date filter - commits before this date (e.g., "yesterday", "2024-12-31")
        author: Filter by commit author (email or name)
        grep: Search commit messages (regex pattern)
        search_content: Pickaxe search (-S) - commits that change the number of
            occurrences of this string
        search_content_regex: Pickaxe search (-G) - commits whose added/removed
            diff text matches this regex, regardless of occurrence count
        search_content_all: With search_content or search_content_regex, show
            the whole commit (--pickaxe-all) rather than just matching files
        files: Commits affecting specific files (list of file paths)
        branch: Specific branch to show log for (default: current branch)
        reverse: Reverse chronological order (oldest first)
        merges: Filter merge commits (None=all, True=only merges, False=no merges)

    Returns:
        Formatted commit log output
    """
    if search_content and search_content_regex:
        return fail(
            "❌ Specify only one of search_content (-S) or search_content_regex (-G)"
        )

    if branch and option_like(branch):
        return fail("❌ Option-like or control-character branch is refused")

    try:
        args: list[str] = []
        if branch:
            args.append(branch)
        if max_count is not None and max_count > 0:
            args.extend(["-n", str(max_count)])
        args.extend(_log_format_args(oneline, format_str, show_signature))
        if graph:
            args.append("--graph")
        args.extend(_log_filter_args(since, until, author, grep))
        args.extend(
            _log_pickaxe_args(search_content, search_content_regex, search_content_all)
        )
        args.extend(_log_tail_args(merges, reverse, files))

        # Get commit log
        log_output = repo.git.log(*args)

        if not log_output.strip():
            return "No commits found matching the specified criteria"

        return log_output

    except GitCommandError as e:
        return fail(f"❌ Log failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Log error: {str(e)}")


def git_show(
    repo: Repo,
    revision: str,
    stat_only: bool = False,
    max_lines: int | None = None,
    show_signature: bool = False,
) -> str:
    """Show commit details with diff and size limiting options"""
    if option_like(revision):
        return fail("❌ Option-like or control-character revision is refused")
    sig_args = ["--show-signature"] if show_signature else []
    try:
        if stat_only:
            # Return only commit info and file statistics
            show_output = repo.git.show("--stat", *sig_args, revision)
            return f"Commit details for {revision}:\n{show_output}"

        # Get full commit details
        show_output = repo.git.show(*sig_args, revision)

        # Apply line limit if specified
        if max_lines and max_lines > 0:
            lines = show_output.split("\n")
            if len(lines) > max_lines:
                truncated_output = "\n".join(lines[:max_lines])
                truncated_output += (
                    f"\n\n... [Truncated: showing {max_lines} of {len(lines)} lines]"
                )
                truncated_output += "\nUse stat_only=true for summary or increase max_lines for more content"
                return truncated_output

        # Check if output is extremely large and warn
        if len(show_output) > 50000:  # 50KB threshold
            lines_count = len(show_output.split("\n"))
            warning = f"⚠️  Large commit detected ({lines_count} lines, ~{len(show_output) // 1000}KB)\n"
            warning += "Consider using stat_only=true for summary or max_lines parameter to limit output\n\n"
            return warning + show_output

        return show_output

    except GitCommandError as e:
        return fail(f"❌ Show failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Show error: {str(e)}")


def git_blame(
    repo: Repo,
    file_path: str,
    line_start: int | None = None,
    line_end: int | None = None,
) -> str:
    """Show blame information for a file"""
    if option_like(file_path):
        return fail("❌ Option-like or control-character file_path is refused")
    try:
        args = [file_path]
        if line_start and line_end:
            args.extend(["-L", f"{line_start},{line_end}"])
        elif line_start:
            args.extend(["-L", f"{line_start},+1"])

        blame_output = repo.git.blame(*args)
        return f"Blame for {file_path}:\n{blame_output}"
    except GitCommandError as e:
        return fail(f"❌ Blame failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Blame error: {str(e)}")


# %H = new (post-move) full SHA, %gD = reflog selector (HEAD@{0}),
# %gs = reflog subject (e.g. "checkout: moving from main to feature")
# Note: %gP gives a reflog selector (HEAD@{N}), not a commit SHA,
# so old_sha is derived from the next entry's new_sha instead.
_REFLOG_SEP = "\x00"
# %x00 makes git emit the NUL; a raw NUL in argv is rejected by the OS.
_REFLOG_FORMAT = "%H%x00%gD%x00%gs"


def _reflog_args(ref: str, max_count: int | None, all_refs: bool) -> list[str]:
    """Build `git reflog show` arguments."""
    args = ["show", f"--format={_REFLOG_FORMAT}", "--no-abbrev", "--no-patch"]

    # max_count <= 0 (or None) means no limit; only positive values constrain.
    if max_count is not None and max_count > 0:
        args.extend(["-n", str(max_count)])

    if all_refs:
        args.append("--all")
    else:
        args.append(ref)
    return args


def _reflog_action(subject: str) -> str:
    """Derive action from subject: verb before ':', keeping any
    parenthetical qualifier that immediately follows the verb.

    Examples:
      "checkout: moving from A to B"    -> "checkout"
      "merge origin/main: Fast-forward" -> "merge"
      "commit (amend): fixup msg"        -> "commit (amend)"
      "rebase (start): checkout main"    -> "rebase (start)"
      "commit (initial import): msg"     -> "commit (initial import)"
    """
    pre_colon = subject.split(":", 1)[0].strip() if subject else ""
    m = re.match(r"^(\w[\w-]*(?:\s+\([^)]*\))?)", pre_colon)
    if m:
        return m.group(1)
    return pre_colon.split()[0] if pre_colon.split() else "unknown"


def _parse_reflog_line(line: str) -> dict | None:
    """Parse one reflog output line; None for blank or malformed lines."""
    line = line.strip()
    if not line:
        return None
    parts = line.split(_REFLOG_SEP)
    if len(parts) < 3:
        return None
    new_sha, label, subject = parts[0], parts[1], parts[2]
    return {
        "new_sha": new_sha,
        "label": label,
        "action": _reflog_action(subject),
        "message": subject,
    }


def git_reflog(
    repo: Repo,
    ref: str = "HEAD",
    max_count: int | None = None,
    all: bool = False,  # noqa: A002
) -> list[dict] | str:
    """Read git reflog (HEAD/ref movement history including non-commit operations).

    Args:
        repo: Git repository object
        ref: Ref to show reflog for (default: HEAD)
        max_count: Maximum number of entries to return
        all: If True, show reflog for all refs (--all)

    Returns:
        List of dicts with keys: new_sha, label, action, message, and
        old_sha (the SHA before this operation, derived from the next entry's
        new_sha since reflog is newest-first; absent for the oldest entry).
        Returns a string starting with '❌' on error.

    Note on old_sha:
        %gP (reflog parent selector) yields a reflog selector like 'HEAD@{1}',
        not a commit SHA. old_sha is instead taken from entry[i+1].new_sha,
        which is always the commit HEAD pointed to before entry[i]'s operation.

        old_sha is provided only for single-ref reflogs (all=False). Under
        all=True, entries from different refs are interleaved so the adjacent
        entry may belong to another ref, making derivation unreliable. old_sha
        is therefore omitted entirely when all=True.
    """
    if option_like(ref):
        return fail("❌ Option-like or control-character ref is refused")
    try:
        raw_output = repo.git.reflog(*_reflog_args(ref, max_count, all))

        if not raw_output.strip():
            return []

        entries = []
        for line in raw_output.splitlines():
            entry = _parse_reflog_line(line)
            if entry is not None:
                entries.append(entry)

        # old_sha for entry[i] = entry[i+1].new_sha (reflog is newest-first).
        # Only valid for single-ref reflogs; under all=True entries from different
        # refs are interleaved so skip derivation entirely.
        if not all:  # noqa: A002
            for i in range(len(entries) - 1):
                entries[i]["old_sha"] = entries[i + 1]["new_sha"]

        # Warn on large output, mirroring git_show's 50KB threshold.
        serialized_size = len(str(entries))
        if serialized_size > 50000:  # 50KB threshold
            entries.append(
                {
                    "warning": (
                        f"⚠️  Large reflog detected ({len(entries) - 1} entries, "
                        f"~{serialized_size // 1000}KB). "
                        "Consider using max_count to limit output."
                    )
                }
            )

        return entries

    except GitCommandError as e:
        return fail(f"❌ Reflog failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Reflog error: {str(e)}")
