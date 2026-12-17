"""Remote operations (push, pull, fetch, remote management) for MCP Git Server."""

from pathlib import Path

from ..identity.refusal import IdentityRefused
from ..utils.git_import import GitCommandError, Repo
from ..utils.tool_failure import fail
from ._operand_guard import OperandRefused, refuse_option_like
from ._protected_paths import check_pull
from ._push_ops import git_push
from ._transport_auth import (
    remote_transport_auth,
    supplied_url_auth,
    transport_env,
)
from .error_text import clean_git_error_text
from .hook_env import hook_missing_tool

__all__ = [
    "git_clone",
    "git_push",
    "git_pull",
    "git_remote_list",
    "git_remote_add",
    "git_remote_remove",
    "git_remote_rename",
    "git_remote_set_url",
    "git_remote_get_url",
    "git_fetch",
]


def git_pull(
    repo: Repo,
    remote: str = "origin",
    branch: str | None = None,
    ff_only: bool = False,
) -> str:
    """Pull changes from remote repository (``ff_only`` = ``--ff-only``)"""
    try:
        refuse_option_like("remote", remote)
        refuse_option_like("branch", branch)
        warnings = check_pull(repo)
        # Get current branch if not specified
        if not branch:
            try:
                branch = repo.active_branch.name
            except TypeError:  # Detached HEAD or no commits
                return fail("❌ No active branch found and no branch specified")

        # Perform pull
        flags = ["--ff-only"] if ff_only else []
        with transport_env(remote_transport_auth(repo, remote)) as extra:
            result = repo.git.pull(*flags, "--end-of-options", remote, branch, **extra)

        return "\n".join(
            [f"✅ Successfully pulled from {remote}/{branch}\n{result}", *warnings]
        )

    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except IdentityRefused as refusal:
        return refusal.as_failure()
    except GitCommandError as e:
        error_text = clean_git_error_text(e.stderr, "stderr")
        if "Authentication failed" in error_text:
            return fail(f"❌ Authentication failed. Check credentials for {remote}")
        elif missing := hook_missing_tool(repo.working_dir, error_text):
            return missing
        elif "merge conflict" in error_text.lower():
            return fail(
                "❌ Pull failed due to merge conflicts. Resolve conflicts and retry"
            )
        else:
            return fail(f"❌ Pull failed (exit {e.status}): {error_text}")
    except Exception as e:
        return fail(f"❌ Pull error: {str(e)}")


def git_remote_list(repo: Repo, verbose: bool = False) -> str:
    """List all remote repositories"""
    try:
        if verbose:
            return repo.git.remote("-v")
        else:
            return repo.git.remote()
    except GitCommandError as e:
        return fail(
            f"❌ Remote list failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Remote list error: {str(e)}")


def git_remote_add(repo: Repo, name: str, url: str) -> str:
    """Add a new remote repository"""
    try:
        refuse_option_like("name", name)
        refuse_option_like("url", url)
        repo.git.remote("add", "--end-of-options", name, url)
        return f"✅ Successfully added remote '{name}' -> {url}"
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except GitCommandError as e:
        return fail(f"❌ Remote add failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Remote add error: {str(e)}")


def git_remote_remove(repo: Repo, name: str) -> str:
    """Remove a remote repository"""
    try:
        refuse_option_like("name", name)
        repo.git.remote("remove", "--end-of-options", name)
        return f"✅ Successfully removed remote '{name}'"
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except GitCommandError as e:
        return fail(
            f"❌ Remote remove failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Remote remove error: {str(e)}")


def git_remote_rename(repo: Repo, old_name: str, new_name: str) -> str:
    """Rename a remote repository"""
    try:
        refuse_option_like("old_name", old_name)
        refuse_option_like("new_name", new_name)
        repo.git.remote("rename", "--end-of-options", old_name, new_name)
        return f"✅ Successfully renamed remote '{old_name}' to '{new_name}'"
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except GitCommandError as e:
        return fail(
            f"❌ Remote rename failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Remote rename error: {str(e)}")


def git_remote_set_url(repo: Repo, name: str, url: str) -> str:
    """Set URL for a remote repository"""
    try:
        refuse_option_like("name", name)
        refuse_option_like("url", url)
        repo.git.remote("set-url", "--end-of-options", name, url)
        return f"✅ Successfully set URL for remote '{name}' -> {url}"
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except GitCommandError as e:
        return fail(
            f"❌ Remote set-url failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Remote set-url error: {str(e)}")


def git_remote_get_url(repo: Repo, name: str) -> str:
    """Get URL for a remote repository"""
    try:
        refuse_option_like("name", name)
        url = repo.git.remote("get-url", "--end-of-options", name)
        return f"Remote '{name}' URL: {url}"
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except GitCommandError as e:
        return fail(
            f"❌ Remote get-url failed: {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Remote get-url error: {str(e)}")


def git_clone(
    repo_url: str,
    target_path: str,
    branch: str | None = None,
    depth: int | None = None,
    single_branch: bool = False,
    recurse_submodules: bool = False,
) -> str:
    """Clone a remote repository to a local path"""
    try:
        refuse_option_like("repo_url", repo_url)
        refuse_option_like("branch", branch)
        if any(c in target_path for c in ("\x00", "\n", "\r")):
            raise OperandRefused("Control-character target_path is refused")
        if target_path.startswith("-"):
            # GitPython passes '--' before url and path; './' keeps it relative.
            target_path = f"./{target_path}"
        target = Path(target_path)
        if not target.parent.exists():
            raise ValueError(f"Parent directory does not exist: {target.parent}")
        if target.exists() and any(target.iterdir()):
            raise ValueError(
                f"Target path already exists and is not empty: {target_path}"
            )

        multi_options = [
            *([f"--branch={branch}"] if branch else []),
            *([f"--depth={depth}"] if depth is not None else []),
            *(["--single-branch"] if single_branch else []),
            *(["--recurse-submodules"] if recurse_submodules else []),
        ]

        with transport_env(supplied_url_auth(None, repo_url)) as extra:
            Repo.clone_from(repo_url, target_path, multi_options=multi_options, **extra)

        return f"✅ Cloned {repo_url} to {target_path}"
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except ValueError:
        raise
    except IdentityRefused as refusal:
        return refusal.as_failure()
    except GitCommandError as e:
        return fail(
            f"❌ Clone failed (exit {e.status}): {clean_git_error_text(e.stderr, 'stderr')}"
        )
    except Exception as e:
        return fail(f"❌ Clone error: {str(e)}")


def git_fetch(
    repo: Repo,
    remote: str = "origin",
    branch: str | None = None,
    prune: bool = False,
) -> str:
    """Fetch changes from remote repository"""
    try:
        refuse_option_like("remote", remote)
        refuse_option_like("branch", branch)
        args = [*(["--prune"] if prune else []), "--end-of-options", remote]
        if branch:
            args.append(branch)

        with transport_env(remote_transport_auth(repo, remote)) as extra:
            repo.git.fetch(*args, **extra)

        if branch:
            return f"✅ Successfully fetched {remote}/{branch}" + (
                " (with prune)" if prune else ""
            )
        else:
            return f"✅ Successfully fetched from {remote}" + (
                " (with prune)" if prune else ""
            )
    except OperandRefused as refused:
        return fail(f"❌ {refused}")
    except IdentityRefused as refusal:
        return refusal.as_failure()
    except GitCommandError as e:
        return fail(f"❌ Fetch failed: {clean_git_error_text(e.stderr, 'stderr')}")
    except Exception as e:
        return fail(f"❌ Fetch error: {str(e)}")
