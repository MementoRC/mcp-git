"""Branch operations for MCP Git Server."""

import fnmatch
import logging
from typing import Any, Literal

from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._head_move_gate import gated_head_move
from ._ignored_guard import ignored_overwrite_failure
from ._lock_retry import run_index_op
from ._operand_guard import option_like, refuse_option_like
from ._pinned_checkout import head_state, verify_checkout
from .error_text import clean_git_error_text

logger = logging.getLogger(__name__)

__all__ = [
    "git_create_branch",
    "git_checkout",
    "git_branch_list",
    "git_merge_base",
]


def _checkout_new_branch(repo: Repo, head: Any, branch_name: str) -> str:
    """Switch to a just-created branch through the index.lock reap/retry path.

    Only the checkout is retried (ref creation does not touch the index), so a
    retry can never fail with "already exists".
    """

    def attempt() -> str:
        try:
            head.checkout()
        except GitCommandError as e:
            return fail(
                f"❌ Branch '{branch_name}' was created but NOT checked out: "
                f"{clean_git_error_text(e.stderr, 'stderr')}"
            )
        return f"✅ Created and switched to branch '{branch_name}'"

    return run_index_op(repo, attempt, "git_create_branch")


def _remote_ref_names(repo: Repo) -> list[str]:
    """Remote refs as full names ('origin/main') and short names ('main')."""
    names: list[str] = []
    try:
        for remote in repo.remotes:
            names.extend(ref.name for ref in remote.refs)
            names.extend(ref.name.split("/")[-1] for ref in remote.refs)
    except Exception:
        # Ignore remote access errors (e.g., no remotes configured)
        pass
    return names


def _create_at(repo: Repo, branch_name: str, sha: str | None, checkout: bool) -> str:
    """Create *branch_name* (at the pinned *sha*, else HEAD); switch to it on request."""
    new_head = (
        repo.create_head(branch_name, sha) if sha else repo.create_head(branch_name)
    )
    if checkout:
        return _checkout_new_branch(repo, new_head, branch_name)
    return f"✅ Created branch '{branch_name}' (HEAD unchanged)"


def git_create_branch(
    repo: Repo,
    branch_name: str,
    base_branch: str | None = None,
    start_point: str | None = None,
    checkout: bool = True,
) -> str:
    """Create a new branch and (by default) switch HEAD to it.

    Matches ``git checkout -b`` semantics: the new branch is created and
    becomes the active branch unless ``checkout=False`` is passed explicitly.
    See issue #162 — silent failure to switch HEAD caused commits to land
    on the previous branch in multi-agent workflows.
    """
    # base_branch is only an operand when no start_point overrides it.
    used_base = None if start_point is not None else base_branch
    for name, value in (
        ("branch_name", branch_name),
        ("base_branch", used_base),
        ("start_point", start_point),
    ):
        if value and option_like(value):
            return fail(f"❌ Option-like or control-character {name} is refused")
    try:
        # Use start_point if provided, otherwise fall back to base_branch
        effective_base = start_point if start_point is not None else base_branch

        # Check if branch already exists
        existing_branches = [branch.name for branch in repo.branches]
        if branch_name in existing_branches:
            return fail(f"❌ Branch '{branch_name}' already exists")

        # Create new branch
        if effective_base:
            # Build list of all valid branch references
            all_branches = existing_branches + _remote_ref_names(repo)

            # Verify base branch exists
            if effective_base not in all_branches:
                return fail(f"❌ Base branch '{effective_base}' not found")

            # The branch starts at the start point (and HEAD follows it with
            # checkout): check what it brings in, even when HEAD stays put.
            return gated_head_move(
                repo,
                effective_base,
                lambda sha: _create_at(repo, branch_name, sha, checkout),
            )
        return _create_at(repo, branch_name, None, checkout)

    except GitCommandError as e:
        return fail(
            f"❌ Branch creation failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Branch creation error: {str(e)}")


def _plan_checkout(repo: Repo, name: str) -> tuple[list[str], str, str] | str:
    """Resolve *name* to ``(git checkout args, ref being switched to, success text)``.

    Returns a failure string when *name* is neither a local branch, a full
    remote ref (detached HEAD) nor the short name of a remote branch.
    """
    if name in [branch.name for branch in repo.branches]:
        return [name], name, f"✅ Switched to branch '{name}'"
    try:
        remote_refs = [ref.name for ref in repo.remote().refs]
    except Exception:
        return fail(f"❌ Branch '{name}' not found")
    if name in remote_refs:
        return [name], name, f"✅ Switched to '{name}' (detached HEAD)"
    if name in [ref.split("/")[-1] for ref in remote_refs]:
        return (
            ["-b", name, f"origin/{name}"],
            f"origin/{name}",
            f"✅ Created and switched to branch '{name}' (tracking origin/{name})",
        )
    return fail(f"❌ Branch '{name}' not found locally or on remote")


def _checkout_orphan(repo: Repo, branch_name: str) -> str:
    """``git checkout --orphan``: unborn branch; index and tree stay as they are."""
    if branch_name in [branch.name for branch in repo.branches]:
        return fail(f"❌ Branch '{branch_name}' already exists")
    repo.git.checkout("--orphan", branch_name)
    return (
        f"✅ Switched to new orphan branch '{branch_name}' (no commits yet; "
        "the previous tree is still staged, use git_rm to clear it)"
    )


def _switch(
    repo: Repo,
    args: list[str],
    ref: str,
    sha: str,
    success: str,
    allow_overwrite_ignored: bool,
) -> str:
    """Run the planned checkout; a start point named by *ref* is pinned to *sha*."""
    blocked = ignored_overwrite_failure(
        repo, ref, "switch to", allow=allow_overwrite_ignored
    )
    if blocked:
        return blocked
    pinned = [sha if arg == ref and len(args) > 1 else arg for arg in args]
    before = head_state(repo)
    repo.git.checkout(*pinned)
    # A bare name is re-resolved by git: HEAD must still be the checked SHA.
    refused = verify_checkout(repo, sha, before)
    if refused:
        return refused
    if args[0] == "-b" and len(args) > 1:  # a SHA start point sets no upstream
        repo.git.branch(f"--set-upstream-to={ref}", args[1])
    return success


def git_checkout(
    repo: Repo,
    branch_name: str,
    orphan: bool = False,
    allow_overwrite_ignored: bool = False,
) -> str:
    """Switch to a branch.

    ``orphan=True`` creates a new unborn branch (``git checkout --orphan``),
    used to rebuild a root commit. Otherwise the switch is refused when it
    would overwrite or remove ignored working-tree files, unless
    ``allow_overwrite_ignored=True`` (issue #283).
    """
    if option_like(branch_name):
        return fail("❌ Option-like or control-character branch_name is refused")
    try:
        if orphan:
            return _checkout_orphan(repo, branch_name)
        plan = _plan_checkout(repo, branch_name)
        if isinstance(plan, str):
            return plan
        args, ref, success = plan
        return gated_head_move(
            repo,
            ref,
            lambda sha: _switch(repo, args, ref, sha, success, allow_overwrite_ignored),
        )

    except GitCommandError as e:
        return fail(f"❌ Checkout failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Checkout error: {str(e)}")


def _resolve_branch_type(
    branch_type: Literal["local", "remote", "all"],
    remote: bool,
    all: bool,  # noqa: A002
) -> Literal["local", "remote", "all"]:
    """Resolve branch_type from new param or legacy bool aliases."""
    legacy_used = remote or all
    explicit_type = branch_type != "local"

    if explicit_type and legacy_used:
        raise ValueError(
            "Cannot combine 'branch_type' with legacy 'remote'/'all' flags. "
            "Use 'branch_type' only."
        )

    if legacy_used:
        if all:
            return "all"
        return "remote"

    return branch_type


def _get_contains_set(repo: Repo, contains: str) -> set[str]:
    """Return set of branch names (stripped) that contain the given commit-ish."""
    refuse_option_like("contains", contains)
    raw = repo.git.branch(f"--contains={contains}")
    names = set()
    for line in raw.splitlines():
        name = line.lstrip("* ").strip()
        if name:
            names.add(name)
    return names


def _get_merged_set(repo: Repo, *, merged: bool) -> set[str]:
    """Return set of branch names filtered by --merged or --no-merged."""
    flag = "--merged" if merged else "--no-merged"
    raw = repo.git.branch(flag)
    names = set()
    for line in raw.splitlines():
        name = line.lstrip("* ").strip()
        if name:
            names.add(name)
    return names


def _build_branch_record(
    name: str,
    sha: str,
    is_current: bool,
    upstream: str | None,
) -> dict[str, Any]:
    return {"name": name, "sha": sha, "is_current": is_current, "upstream": upstream}


def _collect_local_branches(repo: Repo) -> list[dict[str, Any]]:
    """Collect local branch records."""
    try:
        active = repo.active_branch.name
    except TypeError:
        active = None  # detached HEAD

    records = []
    for head in repo.branches:
        try:
            upstream = (
                head.tracking_branch().name
                if head.tracking_branch() is not None
                else None
            )
        except Exception:
            upstream = None
        records.append(
            _build_branch_record(
                name=head.name,
                sha=head.commit.hexsha,
                is_current=(head.name == active),
                upstream=upstream,
            )
        )
    return records


def _collect_remote_branches(repo: Repo) -> list[dict[str, Any]]:
    """Collect remote branch records (remotes/origin/... style names)."""
    records = []
    for remote in repo.remotes:
        for ref in remote.refs:
            if ref.name.endswith("/HEAD"):
                continue
            records.append(
                _build_branch_record(
                    name=ref.name,
                    sha=ref.commit.hexsha,
                    is_current=False,
                    upstream=None,
                )
            )
    return records


def _collect_sorted_branches(
    repo: Repo,
    effective_type: Literal["local", "remote", "all"],
    sort: str,
) -> list[dict[str, Any]]:
    """Collect branches in sorted order using git for-each-ref."""
    patterns: list[str]
    if effective_type == "local":
        patterns = ["refs/heads"]
    elif effective_type == "remote":
        patterns = ["refs/remotes"]
    else:
        patterns = ["refs/heads", "refs/remotes"]

    fmt = "%(refname:short)%00%(objectname)%00%(upstream:short)"
    raw = repo.git.for_each_ref(f"--sort={sort}", f"--format={fmt}", *patterns)

    try:
        active = repo.active_branch.name
    except TypeError:
        active = None  # detached HEAD

    records = []
    for line in raw.splitlines():
        if not line:
            continue
        parts = line.split("\x00")
        if len(parts) < 3:  # pragma: no cover
            continue
        name, sha, upstream = parts[0], parts[1], parts[2]
        # Skip remote HEAD symbolic refs
        if name.endswith("/HEAD"):
            continue
        records.append(
            _build_branch_record(
                name=name,
                sha=sha,
                is_current=(name == active),
                upstream=upstream if upstream else None,
            )
        )
    return records


def _format_branches(records: list[dict[str, Any]]) -> str:
    if not records:
        return "No branches found"
    lines = []
    for r in records:
        marker = "* " if r["is_current"] else "  "
        sha_short = r["sha"][:8]
        upstream_info = f" -> {r['upstream']}" if r["upstream"] else ""
        lines.append(f"{marker}{r['name']} [{sha_short}]{upstream_info}")
    return "Branches:\n" + "\n".join(lines)


def git_branch_list(
    repo: Repo,
    branch_type: Literal["local", "remote", "all"] = "local",
    pattern: str | None = None,
    contains: str | None = None,
    merged: bool | None = None,
    sort: str | None = None,
    # Deprecated back-compat aliases — derive branch_type from these if branch_type
    # is at default ("local") and no explicit branch_type was set.
    remote: bool = False,
    all: bool = False,  # noqa: A002
) -> str:
    """List branches in the repository.

    Args:
        repo: Repository object
        branch_type: Which branches to list — "local" (default), "remote", or "all"
        pattern: Optional fnmatch glob to filter branch names, e.g. 'feature/*'
        contains: commit-ish; only branches containing this commit are returned
        merged: True = only merged into HEAD, False = only unmerged, None = no filter
        sort: Sort key for git for-each-ref, e.g. '-committerdate'. None = legacy path.
        remote: Deprecated. Use branch_type='remote' instead.
        all: Deprecated. Use branch_type='all' instead.

    Returns:
        Formatted string listing branches with sha and upstream info.
    """
    try:
        effective_type = _resolve_branch_type(branch_type, remote, all)

        # Collect candidate records
        if sort is not None:
            records = _collect_sorted_branches(repo, effective_type, sort)
        elif effective_type == "local":
            records = _collect_local_branches(repo)
        elif effective_type == "remote":
            records = _collect_remote_branches(repo)
        else:  # "all"
            records = _collect_local_branches(repo) + _collect_remote_branches(repo)

        # Apply pattern filter
        if pattern and pattern.strip():
            records = [r for r in records if fnmatch.fnmatch(r["name"], pattern)]

        # Apply contains filter
        if contains is not None:
            allowed = _get_contains_set(repo, contains)
            records = [r for r in records if r["name"] in allowed]

        # Apply merged filter
        if merged is not None:
            allowed = _get_merged_set(repo, merged=merged)
            records = [r for r in records if r["name"] in allowed]

        return _format_branches(records)

    except ValueError as e:
        return fail(f"❌ Branch list error: {str(e)}")
    except GitCommandError as e:
        return fail(
            f"❌ Branch list failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Branch list error: {str(e)}")


def git_merge_base(
    repo: Repo,
    ref1: str,
    ref2: str,
) -> str:
    """Find the common ancestor (merge-base) of two references.

    Args:
        repo: Git repository object
        ref1: First reference (branch, commit, or tag)
        ref2: Second reference (branch, commit, or tag)

    Returns:
        Formatted merge-base information including SHA, author, date, and message
    """
    try:
        # Validate inputs for dangerous characters
        dangerous_chars = [";", "|", "&", "`", "$", "(", ")"]
        for ref_name, ref_value in [("ref1", ref1), ("ref2", ref2)]:
            if any(char in ref_value for char in dangerous_chars):
                return fail(
                    f"❌ Invalid characters detected in {ref_name}: {ref_value}"
                )

        # Execute git merge-base
        merge_base_sha = repo.git.merge_base(ref1, ref2)

        # Get commit details for context
        commit = repo.commit(merge_base_sha)

        # Format output
        return (
            f"Merge base: {merge_base_sha[:8]}\n"
            f"Full SHA: {merge_base_sha}\n"
            f"Author: {commit.author.name} <{commit.author.email}>\n"
            f"Date: {commit.committed_datetime.isoformat()}\n"
            f"Message: {commit.message.strip()}"
        )
    except GitCommandError as e:
        return fail(
            f"❌ Error finding merge-base: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Merge-base error: {str(e)}")
