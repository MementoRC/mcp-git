"""``git_merge``: merge any commit-ish into the current branch."""

import subprocess

from ..identity.env_policy import build_child_env
from ..identity.refusal import PROTECTED_PATH_REFUSED, IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import ToolFailure, fail
from ._ignored_guard import ignored_overwrite_failure
from ._incoming_paths import merge_paths, resolve_commit, run_replaying
from ._lock_retry import READ_ONLY_ENV
from ._protected_paths import current_branch_name, gated_call
from .error_text import clean_git_error_text
from .hook_env import hook_missing_tool

__all__ = ["git_merge"]

# %G? codes: G good, U good/unknown validity, X/Y expired, R revoked-key,
# B bad, E cannot check, N none.
_GOOD_SIGNATURE_CODES = {"G", "U", "X", "Y"}


def _resolve_source(
    source_branch: str | None, source: str | None
) -> tuple[str | None, str | None]:
    """Reconcile the ``source_branch`` / ``source`` aliases. Returns ``(ref, error)``."""
    if source_branch and source and source_branch != source:
        return None, fail(
            f"❌ source_branch ('{source_branch}') and source ('{source}') differ; "
            "give only one"
        )
    ref = source_branch or source
    if not ref:
        return None, fail("❌ source (or source_branch) is required")
    if ref.startswith("-"):
        return None, fail(
            f"❌ source must not start with '-': '{ref}' would be parsed as a git option"
        )
    return ref, None


def _check_flags(no_commit: bool, no_ff: bool, ff_only: bool) -> str | None:
    if ff_only and no_ff:
        return fail("❌ ff_only and no_ff are mutually exclusive")
    if ff_only and no_commit:
        return fail("❌ ff_only and no_commit are mutually exclusive")
    return None


_REF_KINDS = {
    "refs/heads/": "branch",
    "refs/remotes/": "remote-tracking branch",
    "refs/tags/": "tag",
}


def _default_message(repo: Repo, sha: str, ref: str, current_branch: str) -> str | None:
    """Git's own default merge message for ``ref``, which is merged by SHA.

    Returns None when it cannot be built (git then words it from the SHA).
    """
    full = str(
        repo.git.execute(
            ["git", "rev-parse", "--symbolic-full-name", "--end-of-options", ref],
            env=READ_ONLY_ENV,
        )
    ).strip()
    desc = f"commit '{ref}'"
    for prefix, kind in _REF_KINDS.items():
        if full.startswith(prefix):
            desc = f"{kind} '{full[len(prefix) :]}' of ."
            break
    done = subprocess.run(
        ["git", "fmt-merge-msg", "--into-name", current_branch],
        cwd=repo.working_dir,
        input=f"{sha}\t\t{desc}\n",
        env=build_child_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def _head_sha(repo: Repo) -> str:
    return repo.git.rev_parse("HEAD").strip()


def _merge_unmoved(
    repo: Repo, head_before: str, argv: list[str], branch: str | None = None
) -> str:
    """Merge only if HEAD is still the commit (and branch) the check previewed.

    Runs inside ``gated_call``'s repository lock (closes the check-then-act
    window). A different branch at the same commit is refused too: the merge
    would land on a branch whose paths were not the ones checked.
    """
    now = _head_sha(repo)
    if now != head_before:
        return IdentityRefused(
            PROTECTED_PATH_REFUSED,
            None,
            None,
            f"HEAD moved after the protected-path check (checked "
            f"{head_before[:12]}, now {now[:12]}); refusing the merge. Retry it.",
        ).as_failure()
    if branch is not None and (on := current_branch_name(repo)) != branch:
        return IdentityRefused(
            PROTECTED_PATH_REFUSED,
            None,
            None,
            f"the checked-out branch changed after the protected-path check "
            f"(checked '{branch}', now '{on or 'detached HEAD'}'); refusing the "
            "merge. Retry it.",
        ).as_failure()
    return run_replaying(repo, "merge", *argv)


def _signature_report(repo: Repo, head_before: str) -> str:
    """Signing status line for a merge commit created by this call, else ''."""
    head = _head_sha(repo)
    if head == head_before or len(repo.commit(head).parents) < 2:
        return ""
    code = repo.git.log("-1", "--format=%G?", head).strip()
    short = head[:8]
    if code in _GOOD_SIGNATURE_CODES:
        return f"\n🔒 Merge commit {short} has a VERIFIED GPG signature"
    if code == "N":
        return (
            f"\n⚠️ Merge commit {short} is UNSIGNED "
            "(set commit.gpgsign or sign it with git_commit --amend)"
        )
    return f"\n⚠️ Merge commit {short} GPG signature status: {code} (not verified)"


def _merge_argv(
    ref: str, message: str | None, no_commit: bool, no_ff: bool, ff_only: bool
) -> list[str]:
    args = []
    if no_commit:
        args.append("--no-commit")
    if no_ff or no_commit:
        # --no-commit alone would silently fast-forward and stage nothing.
        args.append("--no-ff")
    if ff_only:
        args.append("--ff-only")
    args.append(ref)
    if message:
        args.extend(["-m", message])
    return args


def _merge_failure(repo: Repo, error_text: str) -> str:
    """Failure text for a ``git merge`` that exited non-zero with *error_text*."""
    if missing := hook_missing_tool(repo.working_dir, error_text):
        return missing
    if "conflict" in error_text.lower():
        return fail("❌ Merge failed due to conflicts. Resolve conflicts and commit")
    return fail(f"❌ Merge failed: {error_text}")


def git_merge(
    repo: Repo,
    source_branch: str | None = None,
    strategy: str = "merge",
    message: str | None = None,
    allow_overwrite_ignored: bool = False,
    source: str | None = None,
    no_commit: bool = False,
    no_ff: bool = False,
    ff_only: bool = False,
) -> str:
    """Merge a commit-ish (SHA, tag, branch, remote ref) into the current branch.

    ``source`` is an alias of ``source_branch``. ``no_commit`` leaves the merge
    staged; ``no_ff`` forces a merge commit; ``ff_only`` refuses a non-fast-forward.
    Refused when the merge would overwrite ignored files unless
    ``allow_overwrite_ignored=True`` (issue #283). A created merge commit's GPG
    signature status is reported.
    """
    ref, error = _resolve_source(source_branch, source)
    if error or ref is None:
        return error or fail("❌ source is required")
    flag_error = _check_flags(no_commit, no_ff, ff_only)
    if flag_error:
        return flag_error
    try:
        current_branch = repo.active_branch.name
        try:
            sha = resolve_commit(repo, ref)
        except ValueError:
            return fail(f"❌ Source '{ref}' not found (not a commit-ish)")

        blocked = ignored_overwrite_failure(
            repo, sha, "merge", allow=allow_overwrite_ignored, only_changed=True
        )
        if blocked:
            return blocked

        head_before = _head_sha(repo)
        # The checked SHA is the merged SHA. Git cannot name a merged SHA after the
        # ref it came from (GITHEAD_<sha> is not read for the message), so the
        # default message is rebuilt by git's own fmt-merge-msg.
        text = message or _default_message(repo, sha, ref, current_branch)
        argv = _merge_argv(sha, text, no_commit, no_ff, ff_only)
        result = gated_call(
            repo,
            lambda: merge_paths(repo, sha, head_before),
            lambda: _merge_unmoved(repo, head_before, argv, current_branch),
        )
        if isinstance(result, ToolFailure):
            return result
        if no_commit:
            return (
                f"✅ Merged {ref} into {current_branch}: changes are staged and "
                f"uncommitted (no_commit); run git_commit to conclude\n{result}"
            )
        report = _signature_report(repo, head_before)
        return f"✅ Successfully merged {ref} into {current_branch}\n{result}{report}"

    except GitCommandError as e:
        return _merge_failure(repo, clean_git_error_text(e.stderr, "stderr"))
    except Exception as e:
        return fail(f"❌ Merge error: {str(e)}")
