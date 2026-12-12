"""Git domain tool registration for lean MCP interface."""

import logging
from typing import Any

from ..git import operations as git_ops
from ..git._lock_retry import run_index_op
from ..git._protected_paths import serialized
from ..git._tag_ops import git_tag_create, git_tag_delete, git_tag_list
from ..git.merge_ops import git_merge_file
from ..git.models import (
    GitAbort,
    GitAdd,
    GitApply,
    GitBranchDelete,
    GitBranchList,
    GitBranchUpdate,
    GitCheckout,
    GitCherryPick,
    GitClone,
    GitCommit,
    GitConfigGet,
    GitConfigList,
    GitConfigSet,
    GitContinue,
    GitCreateBranch,
    GitDiff,
    GitDiffBranches,
    GitDiffStaged,
    GitDiffUnstaged,
    GitFetch,
    GitInit,
    GitLog,
    GitLsFiles,
    GitMerge,
    GitMergeBase,
    GitMergeFile,
    GitMergeTree,
    GitPull,
    GitPush,
    GitRebase,
    GitReflog,
    GitRemoteAdd,
    GitRemoteGetUrl,
    GitRemoteList,
    GitRemoteRemove,
    GitReset,
    GitRestore,
    GitRm,
    GitShow,
    GitStashDrop,
    GitStashList,
    GitStashPop,
    GitStashPush,
    GitStatus,
    GitSubmoduleAdd,
    GitSubmoduleStatus,
    GitSubmoduleSync,
    GitSubmoduleUpdate,
    GitTagCreate,
    GitTagDelete,
    GitTagList,
    GitUpdateIndex,
    GitWorktreeAdd,
    GitWorktreeList,
    GitWorktreeRemove,
)
from ..git.operations_extended import (
    git_branch_delete,
    git_branch_update,
    git_merge_tree,
    git_restore,
    git_rm,
    git_worktree_add,
    git_worktree_list,
    git_worktree_remove,
)
from ..utils.git_import import InvalidGitRepositoryError, NoSuchPathError, Repo
from .interface import ToolDefinition
from .registry_git_bundle import bundle_tool_definitions

logger = logging.getLogger(__name__)


def _register_git_tools(interface: Any, git_service: Any):
    """Register all Git domain tools."""

    def wrap_repo_op(
        op_func,
        param_map: dict[str, str] | None = None,
        mutates_index: bool = False,
    ):
        """Wrap a git operation that takes Repo as first argument.

        param_map renames public schema parameter names to the implementation's
        internal names (e.g. "format" -> "format_str", where the internal name
        avoids shadowing a builtin). Without it the public name is forwarded
        verbatim and the call fails with an unexpected-keyword TypeError
        (issue #196).

        mutates_index is an explicit opt-in (never inferred from the function
        name) that gates the stale index.lock reaper: only tools that
        genuinely write to the index pay the (cheap, stat-only) reaper check
        before the underlying git op runs. git_status also opts in (an
        orphaned lock should not linger behind a status check); other
        read-only tools (git_diff*, git_log, ...) leave it at False.
        """

        def wrapper(repo_path: str, **kwargs):
            if param_map:
                for public_name, internal_name in param_map.items():
                    if public_name in kwargs:
                        kwargs[internal_name] = kwargs.pop(public_name)
            # These RE-RAISE rather than return a "❌ ..." string on purpose:
            # a raise is what _wrap_tool turns into an error-shaped result, so
            # the envelope reports status "error" on both transports (#232);
            # returning a string would silently downgrade it to "success".
            try:
                repo = Repo(repo_path)
            except NoSuchPathError as err:
                raise ValueError(f"repo_path does not exist: {repo_path}") from err
            except InvalidGitRepositoryError as err:
                raise ValueError(
                    f"repo_path is not a git repository: {repo_path}"
                ) from err
            if mutates_index:
                # Pre-reap + one reap-and-retry on an index.lock conflict (#292).
                return run_index_op(
                    repo,
                    lambda: op_func(repo, **kwargs),
                    getattr(op_func, "__name__", None),
                )
            return op_func(repo, **kwargs)

        return wrapper

    git_tools = [
        # Read-only, but opts into the reaper so a stale lock is cleared before the next write (#276).
        ToolDefinition(
            name="git_status",
            implementation=wrap_repo_op(git_ops.git_status, mutates_index=True),
            description="Shows the working tree status",
            schema=GitStatus.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_diff_unstaged",
            implementation=wrap_repo_op(git_ops.git_diff_unstaged),
            description="Shows changes in the working directory that are not yet staged; context_lines sets -U<n>",
            schema=GitDiffUnstaged.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_diff_staged",
            implementation=wrap_repo_op(git_ops.git_diff_staged),
            description="Shows changes that are staged for commit; context_lines sets -U<n>",
            schema=GitDiffStaged.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_diff",
            implementation=wrap_repo_op(git_ops.git_diff),
            description="Shows differences between branches or commits; context_lines sets -U<n>",
            schema=GitDiff.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_commit",
            implementation=wrap_repo_op(git_ops.git_commit, mutates_index=True),
            description="Records GPG-signed changes; optional author, date (ISO 8601) and reuse_message_from (-C); no_verify (--no-verify, still signed)",
            schema=GitCommit.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_add",
            implementation=wrap_repo_op(git_ops.git_add, mutates_index=True),
            description="Adds file contents to the staging area; force=True stages gitignored files (-f)",
            schema=GitAdd.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_reset",
            implementation=wrap_repo_op(
                serialized(git_ops.git_reset), mutates_index=True
            ),
            description="Reset repository with advanced options (--soft, --mixed, --hard)",
            schema=GitReset.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_update_index",
            implementation=wrap_repo_op(
                serialized(git_ops.git_update_index), mutates_index=True
            ),
            description="Updates the git index directly: --chmod=+x/-x, --add (register untracked/ignored files), --remove; at least one required",
            schema=GitUpdateIndex.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_ls_files",
            implementation=wrap_repo_op(git_ops.git_ls_files),
            description="Lists files tracked by git, optionally showing the index mode via -s",
            schema=GitLsFiles.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_log",
            implementation=wrap_repo_op(
                git_ops.git_log, param_map={"format": "format_str"}
            ),
            description=(
                "Shows the commit logs, with optional message (grep) and "
                "content (-S/-G) search"
            ),
            schema=GitLog.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_reflog",
            implementation=wrap_repo_op(git_ops.git_reflog),
            description="Read git reflog (HEAD/ref movement history incl. non-commit ops)",
            schema=GitReflog.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_create_branch",
            implementation=wrap_repo_op(serialized(git_ops.git_create_branch)),
            description="Creates a new branch from an optional base branch",
            schema=GitCreateBranch.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_checkout",
            implementation=wrap_repo_op(
                serialized(git_ops.git_checkout), mutates_index=True
            ),
            description="Switches branches; refuses to clobber ignored files unless allow_overwrite_ignored; orphan=True makes an unborn branch",
            schema=GitCheckout.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_show",
            implementation=wrap_repo_op(git_ops.git_show),
            description='Shows a commit; show_signature=true adds GPG output. Read a file at a commit with revision="<rev>:<path>" (e.g. "a9b0382:pyproject.toml"); max_lines caps output',
            schema=GitShow.model_json_schema(),
            domain="git",
            complexity="core",
            keywords=("revision", "file at commit", "cat-file", "blob"),
        ),
        ToolDefinition(
            name="git_init",
            implementation=git_ops.git_init,  # git_init takes path directly, not Repo
            description="Initialize a new Git repository",
            schema=GitInit.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_clone",
            implementation=git_ops.git_clone,  # git_clone takes no Repo, operates directly
            description="Clone a remote repository to a local path",
            schema=GitClone.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_push",
            implementation=wrap_repo_op(serialized(git_ops.git_push)),
            description="Push commits to remote repository",
            schema=GitPush.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_pull",
            implementation=wrap_repo_op(serialized(git_ops.git_pull)),
            description="Pull changes from remote repository; ff_only refuses non-fast-forward pulls (--ff-only)",
            schema=GitPull.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_diff_branches",
            implementation=wrap_repo_op(git_ops.git_diff_branches),
            description="Show differences between two branches",
            schema=GitDiffBranches.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_rebase",
            implementation=wrap_repo_op(git_ops.git_rebase, mutates_index=True),
            description="Rebase branch onto another. Supports --onto <new_base> <fork_point> [<branch>] for moving branches between bases. Options: root (--root, exclusive with target_branch/onto), rebase_merges, gpg_sign (rewritten commits are always signed when server enforces signing), committer_date_is_author_date. Non-interactive; no exec",
            schema=GitRebase.model_json_schema(),
            domain="git",
            complexity="advanced",
        ),
        ToolDefinition(
            name="git_merge",
            implementation=wrap_repo_op(git_ops.git_merge, mutates_index=True),
            description="Merge a commit-ish (branch, tag, remote ref or SHA) into the current branch; source is an alias of source_branch. Options: no_commit (stage only), no_ff, ff_only (exclusive with no_ff/no_commit). Reports the merge commit's GPG signature status (VERIFIED GPG signature, UNSIGNED, or code). Refuses to clobber ignored files unless allow_overwrite_ignored",
            schema=GitMerge.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_apply",
            implementation=wrap_repo_op(git_ops.git_apply, mutates_index=True),
            description="Apply a unified-diff patch (patch_path or inline patch_text) to the working tree. Options: check (dry run, --check), index (also update the index), three_way (--3way), reverse (-R). Returns touched files with +/- counts; on failure returns git's stderr and changes nothing",
            schema=GitApply.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_cherry_pick",
            implementation=wrap_repo_op(git_ops.git_cherry_pick, mutates_index=True),
            description="Apply a commit to the current branch (GPG-signed when enforced); mainline selects the parent (-m) for merge commits",
            schema=GitCherryPick.model_json_schema(),
            domain="git",
            complexity="advanced",
        ),
        ToolDefinition(
            name="git_abort",
            implementation=wrap_repo_op(serialized(git_ops.git_abort)),
            description="Abort an in-progress git operation (rebase, merge, cherry-pick)",
            schema=GitAbort.model_json_schema(),
            domain="git",
            complexity="advanced",
        ),
        ToolDefinition(
            name="git_continue",
            implementation=wrap_repo_op(git_ops.git_continue),
            description="Continue an in-progress git operation after resolving conflicts",
            schema=GitContinue.model_json_schema(),
            domain="git",
            complexity="advanced",
        ),
        # Remote operations
        ToolDefinition(
            name="git_fetch",
            implementation=wrap_repo_op(git_ops.git_fetch),
            description="Fetch changes from remote repository",
            schema=GitFetch.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_remote_add",
            implementation=wrap_repo_op(git_ops.git_remote_add),
            description="Add a remote repository",
            schema=GitRemoteAdd.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_remote_remove",
            implementation=wrap_repo_op(git_ops.git_remote_remove),
            description="Remove a remote repository",
            schema=GitRemoteRemove.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_remote_list",
            implementation=wrap_repo_op(git_ops.git_remote_list),
            description="List remote repositories",
            schema=GitRemoteList.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_remote_get_url",
            implementation=wrap_repo_op(git_ops.git_remote_get_url),
            description="Get URL of a remote repository",
            schema=GitRemoteGetUrl.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_merge_base",
            implementation=wrap_repo_op(git_ops.git_merge_base),
            description="Find the common ancestor (merge-base) of two references",
            schema=GitMergeBase.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        # Stash operations
        ToolDefinition(
            name="git_stash_list",
            implementation=wrap_repo_op(git_ops.git_stash_list),
            description="List all stashes in the repository",
            schema=GitStashList.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_stash_push",
            implementation=wrap_repo_op(
                serialized(git_ops.git_stash_push), mutates_index=True
            ),
            description="Create a new stash with optional message",
            schema=GitStashPush.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_stash_pop",
            implementation=wrap_repo_op(git_ops.git_stash_pop, mutates_index=True),
            description="Apply and remove a stash (defaults to latest)",
            schema=GitStashPop.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_stash_drop",
            implementation=wrap_repo_op(
                serialized(git_ops.git_stash_drop), mutates_index=True
            ),
            description="Remove a stash without applying it",
            schema=GitStashDrop.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        # Submodule operations
        ToolDefinition(
            name="git_submodule_status",
            implementation=wrap_repo_op(git_ops.git_submodule_status),
            description="List submodules and their current status (paths, SHAs, branches)",
            schema=GitSubmoduleStatus.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_submodule_add",
            implementation=wrap_repo_op(git_ops.git_submodule_add),
            description="Add a new submodule to the repository",
            schema=GitSubmoduleAdd.model_json_schema(),
            domain="git",
            complexity="focused",
            # Submodule paths are repo-relative by git convention (gitmodules(5)).
            # Exempting "path" lets callers pass "sub-packages/remote-iface"
            # instead of an absolute path that would poison .gitmodules (issue #168).
            relative_path_params={"path"},
        ),
        ToolDefinition(
            name="git_submodule_update",
            implementation=wrap_repo_op(git_ops.git_submodule_update),
            description="Update submodules (init, recursive, or from remote)",
            schema=GitSubmoduleUpdate.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_submodule_sync",
            implementation=wrap_repo_op(git_ops.git_submodule_sync),
            description="Sync submodule URLs from .gitmodules to .git/config",
            schema=GitSubmoduleSync.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        # Config operations
        ToolDefinition(
            name="git_config_get",
            implementation=wrap_repo_op(git_ops.git_config_get),
            description="Read a git config value by key",
            schema=GitConfigGet.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_config_set",
            implementation=wrap_repo_op(git_ops.git_config_set),
            description="Set a git config value (key/value, optional scope or file)",
            schema=GitConfigSet.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_config_list",
            implementation=wrap_repo_op(git_ops.git_config_list),
            description="List all git config entries (optionally scoped or from a specific file)",
            schema=GitConfigList.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_restore",
            implementation=wrap_repo_op(git_restore, mutates_index=True),
            description="Restore working tree files or unstage files (git restore / git restore --staged)",
            schema=GitRestore.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_branch_list",
            implementation=wrap_repo_op(git_ops.git_branch_list),
            description="List branches (local, remote, or all) with optional pattern, contains, and merged filters",
            schema=GitBranchList.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_branch_update",
            implementation=wrap_repo_op(git_branch_update),
            description="Force-update a branch ref or delete a branch",
            schema=GitBranchUpdate.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_branch_delete",
            implementation=wrap_repo_op(git_branch_delete),
            description="Delete a local git branch; refuses unmerged branches (-d) unless force=True (-D)",
            schema=GitBranchDelete.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_tag_create",
            implementation=wrap_repo_op(git_tag_create),
            description="Create a local git tag (lightweight, annotated, or GPG-signed)",
            schema=GitTagCreate.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_tag_list",
            implementation=wrap_repo_op(git_tag_list),
            description="List tags, optionally filtered by glob pattern or --points-at commit",
            schema=GitTagList.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_tag_delete",
            implementation=wrap_repo_op(git_tag_delete),
            description="Delete a local git tag",
            schema=GitTagDelete.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_worktree_list",
            implementation=wrap_repo_op(git_worktree_list),
            description="List all worktrees in the repository",
            schema=GitWorktreeList.model_json_schema(),
            domain="git",
            complexity="core",
        ),
        ToolDefinition(
            name="git_worktree_remove",
            implementation=wrap_repo_op(git_worktree_remove, mutates_index=True),
            description="Remove a worktree (with optional force for modified worktrees)",
            schema=GitWorktreeRemove.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_worktree_add",
            implementation=wrap_repo_op(git_worktree_add, mutates_index=True),
            description="Create a new linked worktree (detached, existing branch, or new branch)",
            schema=GitWorktreeAdd.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_merge_tree",
            implementation=wrap_repo_op(git_merge_tree),
            description="Dry-run merge conflict detection without modifying working tree; returns the merged tree OID",
            schema=GitMergeTree.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
        ToolDefinition(
            name="git_merge_file",
            implementation=wrap_repo_op(git_merge_file),
            description="Three-way merge of a single file across three revisions, returning merged content with conflict markers",
            schema=GitMergeFile.model_json_schema(),
            domain="git",
            complexity="focused",
            # `path` names a path inside a git revision, not one on disk, so it
            # must stay repo-relative. `output_path` is a real filesystem
            # destination and deliberately stays subject to the absolute check.
            relative_path_params={"path"},
        ),
        ToolDefinition(
            name="git_rm",
            implementation=wrap_repo_op(git_rm, mutates_index=True),
            description="Remove a single file from working tree and/or index (safe: no wildcards, no directories)",
            schema=GitRm.model_json_schema(),
            domain="git",
            complexity="focused",
        ),
    ]

    git_tools += bundle_tool_definitions(wrap_repo_op)
    for tool in git_tools:
        interface.register_tool(tool)

    logger.info(f"Registered {len(git_tools)} Git tools")
