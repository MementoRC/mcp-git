# mcp-server-git: A git MCP server

<!-- CI Test - investigating workflow trigger issues -->

## Overview

A Model Context Protocol server for Git repository interaction and automation. This server provides tools to read, search, and manipulate Git repositories via Large Language Models.

Please note that mcp-server-git is currently in early development. The functionality and available tools are subject to change and expansion as we continue to develop and improve the server.

### Tools

1. `git_status`
   - Shows the working tree status
   - Input:
     - `repo_path` (string): Path to Git repository
   - Returns: Current status of working directory as text output

2. `git_diff_unstaged`
   - Shows changes in working directory not yet staged
   - Input:
     - `repo_path` (string): Path to Git repository
   - Returns: Diff output of unstaged changes

3. `git_diff_staged`
   - Shows changes that are staged for commit
   - Input:
     - `repo_path` (string): Path to Git repository
   - Returns: Diff output of staged changes

4. `git_diff`
   - Shows differences between branches or commits
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `target` (string): Target branch or commit to compare with
   - Returns: Diff output comparing current state with target

5. `git_commit`
   - Records changes to the repository
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `message` (string): Commit message
   - Returns: Confirmation with new commit hash

6. `git_add`
   - Adds file contents to the staging area with support for batch operations
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `files` (string[], optional): Array of file paths to stage (use `["."]` to stage everything)
     - `update_only` (boolean, optional): Stage only tracked file updates and deletions (git add -u)
     - `patterns` (string[], optional): Array of glob patterns to match files (e.g., ["*.py", "src/**/*.js"])
   - Returns: Confirmation of staged files
   - Note: Only one of files, update_only, or patterns should be specified

7. `git_reset`
   - Unstages all staged changes
   - Input:
     - `repo_path` (string): Path to Git repository
   - Returns: Confirmation of reset operation

8. `git_log`
   - Shows the commit logs with advanced filtering and formatting
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `max_count` (number, optional): Maximum number of commits to show (default: 10)
     - `oneline` (boolean, optional): Compact format showing hash and message only (default: false)
     - `graph` (boolean, optional): Show merge graph structure (default: false)
     - `format` (string, optional): Custom format string (e.g., "%h - %s (%an)")
     - `since` (string, optional): Show commits after date (e.g., "2024-01-01", "1 week ago")
     - `until` (string, optional): Show commits before date (e.g., "yesterday", "2024-12-31")
     - `author` (string, optional): Filter by author name or email
     - `grep` (string, optional): Search commit messages with regex pattern
     - `files` (string[], optional): Show only commits affecting these files
     - `branch` (string, optional): Show log for specific branch (default: current)
     - `reverse` (boolean, optional): Show commits in reverse chronological order (default: false)
     - `merges` (boolean, optional): Filter merge commits (null=all, true=only merges, false=no merges)
   - Returns: Formatted commit log matching specified criteria
   - Examples:
     - Find recent fix commits: `{repo_path: ".", max_count: 20, grep: "fix:", oneline: true}`
     - Changes by author: `{repo_path: ".", author: "john@example.com", since: "1 month ago"}`
     - File history: `{repo_path: ".", files: ["src/main.py"], max_count: 50}`

9. `git_create_branch`
   - Creates a new branch
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `branch_name` (string): Name of the new branch
     - `base_branch` (string, optional): Starting point for the new branch
   - Returns: Confirmation of branch creation
10. `git_checkout`
   - Switches branches
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `branch_name` (string): Name of branch to checkout
   - Returns: Confirmation of branch switch
11. `git_show`
   - Shows the contents of a commit
   - Inputs:
     - `repo_path` (string): Path to Git repository
     - `revision` (string): The revision (commit hash, branch name, tag) to show
   - Returns: Contents of the specified commit
12. `git_init`
   - Initializes a Git repository
   - Inputs:
     - `repo_path` (string): Path to directory to initialize git repo
   - Returns: Confirmation of repository initialization

### Azure DevOps Integration

The server provides Azure DevOps integration for monitoring and analyzing Azure Pipelines builds:

1. `azure_get_build_status`
   - Get status of an Azure DevOps build/pipeline run
   - Inputs:
     - `project` (string): The project name or ID
     - `build_id` (integer): The build ID
   - Returns: Formatted build status information including definition, status, result, branch, and timing

2. `azure_get_build_logs`
   - Get logs from an Azure DevOps build
   - Inputs:
     - `project` (string): The project name or ID
     - `build_id` (integer): The build ID
     - `log_id` (integer, optional): Specific log ID to retrieve. If omitted, lists all logs
   - Returns: Log content or list of available logs

3. `azure_get_failing_jobs`
   - Get detailed information about failing jobs in an Azure DevOps build
   - Inputs:
     - `project` (string): The project name or ID
     - `build_id` (integer): The build ID
     - `include_logs` (boolean, optional): Whether to include log excerpts (default: true)
   - Returns: Detailed failure information including error messages and log excerpts

**Configuration**: Azure DevOps integration requires setting `AZURE_DEVOPS_TOKEN` and `AZURE_DEVOPS_ORG` environment variables. See the Environment Variables section for details.

### Lean MCP Interface (Context-Optimized)

The server provides an alternative **lean interface** that reduces context consumption by ~97% (from ~30k tokens to ~900 tokens). Instead of exposing all 64 tools upfront, it uses a 3-meta-tool pattern:

| Meta-Tool | Purpose |
|-----------|---------|
| `discover_tools(pattern)` | List available tools with optional filtering |
| `get_tool_spec(tool_name)` | Get full schema for a specific tool on-demand |
| `execute_tool(tool_name, params)` | Execute any tool dynamically |

**Tool Coverage**: All 64 tools remain accessible (27 git, 34 GitHub, 3 Azure DevOps).

**Usage Example**:
```python
# 1. Discover available tools (optional filtering)
discover_tools("pr")  # Returns 11 PR-related tools

# 2. Get schema when needed
get_tool_spec("github_create_pr")  # Returns full parameter schema

# 3. Execute the tool
execute_tool("github_create_pr", {
    "repo_owner": "owner",
    "repo_name": "repo",
    "title": "feat: new feature",
    "head": "feature-branch",
    "base": "main"
})
```

**Configuration**: Use the `mcp-git-lean` entry point:
```json
"mcpServers": {
  "git-lean": {
    "command": "pixi",
    "args": ["run", "-m", "mcp-git-lean", "--repository", "path/to/repo"]
  }
}
```

### Important: Repository Path Resolution

The `repo_path` parameter in all git tools supports the following behaviors:

- **Absolute paths**: Always used directly (e.g., `/home/user/my-repo`)
- **"." (current directory)**: Resolves to the bound repository when the server is started with the `--repository` parameter. If no repository is bound, the operation will fail with a clear error message.
- **Relative paths**: Converted to absolute paths relative to the current working directory. For best reliability, use absolute paths or bind a repository with `--repository`.

**Recommended Usage**:
- When starting the server, use the `--repository` parameter to bind to a specific repository
- In tool calls, use `repo_path: "."` to reference the bound repository
- For operations on different repositories, provide absolute paths

**Example**:
```bash
# Start server bound to a repository
mcp-server-git --repository /path/to/my-repo

# Then use "." in tool calls to reference the bound repository
# This prevents cross-repository contamination
```

## Installation

### Using uv (recommended)

When using [`uv`](https://docs.astral.sh/uv/) no specific installation is needed. We will
use [`uvx`](https://docs.astral.sh/uv/guides/tools/) to directly run *mcp-server-git*.

### Using PIP

Alternatively you can install `mcp-server-git` via pip:

```
pip install mcp-server-git
```

Note: For development, use `pixi install` instead of pip for proper dependency management.

After installation, you can run it as a script using:

```
python -m mcp_server_git
```

## Configuration

### Environment Variables

The server supports loading environment variables from `.env` files with the following precedence order:

1. **Project-specific .env file** - `.env` file in the current working directory
2. **Repository-specific .env file** - `.env` file in the repository directory (when using `--repository` argument)
3. **ClaudeCode working directory .env file** - `.env` file in ClaudeCode workspace root (automatically detected)
4. **System environment variables** - Standard environment variables

#### Example .env file

Create a `.env` file in your project directory or ClaudeCode workspace:

```bash
# GitHub API Token for GitHub integration features
# Get your token from: https://github.com/settings/tokens
GITHUB_TOKEN=your_github_token_here

# Optional: Custom GitHub API base URL (for GitHub Enterprise)
# GITHUB_API_BASE_URL=https://api.github.com

# Azure DevOps Configuration
# Get your Personal Access Token from: https://dev.azure.com/{organization}/_usersSettings/tokens
# The token should have 'Build (Read)' scope at minimum
AZURE_DEVOPS_TOKEN=your_azure_devops_pat_token_here
AZURE_DEVOPS_ORG=your_organization_name

# Optional: Log level for debugging
# LOG_LEVEL=INFO
```

**Note**: The `.env` file is loaded automatically when the server starts. The server intelligently detects ClaudeCode workspace directories by traversing up from both the current working directory and the repository path (if provided via `--repository` argument). If no `.env` files are found, the server will use system environment variables.

**For ClaudeCode users**: If you have your `.env` file in your ClaudeCode workspace root (e.g., `/home/memento/ClaudeCode/.env`), it will be automatically detected and loaded when running the MCP server from any subdirectory within that workspace.

### Per-repo GitHub identities

Lets selected repos push, commit and call the GitHub API as a different identity (for example a bot). Every repo not listed behaves exactly as before.

**Map file**: `$MCP_GIT_IDENTITIES`, default `~/.config/mcp-git/identities.toml`:

```toml
[identities.roth-bot]
env_file = "~/.config/gh/roth-bot.env"
repos = ["MementoRC/roth_planner"]   # Owner/repo, case-insensitive
owners = ["roth-org"]                # optional: owner logins for owner-level resources
```

`owners` (optional, case-insensitive exact match) is the only way an identity is used for owner-level resources such as `github_project_*` tools. A `repos` entry is never promoted to owner level: an owner not listed in any `owners` uses the default `GITHUB_TOKEN`. Listing the same owner under two identities, or a non-list `owners`, makes the map invalid (fail closed).

**Env file** (read only, never loaded into the server's environment; `chmod 600`). `GITHUB_TOKEN`, `GPG_SIGNING_KEY`, `GIT_AUTHOR_NAME` and `GIT_AUTHOR_EMAIL` are required; the committer keys are optional and default to the author:

```
GITHUB_TOKEN=...
GPG_SIGNING_KEY=...
GIT_AUTHOR_NAME=...
GIT_AUTHOR_EMAIL=...
GIT_COMMITTER_NAME=...
GIT_COMMITTER_EMAIL=...
```

**`owner_logins`** (under `[policy]`, for the actor guard): list **every owner-equivalent account** you control, for example `owner_logins = ["your-login"]`. The guard refuses (strict) or warns (non-strict) when a mapped identity's credential acts as one of them. It cannot discover other accounts you control, so an account missing from this list is not checked.

**Oracle-gated repos: agents never merge.** On a gated repo every merge route is refused with `GATED_REPO_MERGE_REFUSED`, for every identity and regardless of `strict`: `github_merge_pr`, auto-merge, `PUT /repos/{o}/{r}/pulls/{n}/merge`, `POST /repos/{o}/{r}/merges`, the GraphQL mutations `mergePullRequest`, `enablePullRequestAutoMerge`, `enqueuePullRequest` and `mergeBranch`, and `gh pr merge` / `gh api` merge routes. The owner approves as code owner and merges by hand in the GitHub UI. Enforced at dispatch (the `merges_pr` registry tag) and again in the GitHub client and the `gh` runner. Merges on other repos are unchanged. A repo is gated when either holds:

```toml
[policy]
gated_repos = ["owner/repo"]              # configured list (default: empty)
gated_ruleset_names = ["oracle-ruleset"]  # default; an ACTIVE ruleset with one of these names gates the repo
```

The ruleset lookup (`GET /repos/{o}/{r}/rulesets`) is cached per repo for 5 minutes. If it fails (network, 403, bad response) the merge is **refused** (fail closed) and the failure is not cached. Both keys follow the file (mtime reload), like `owner_logins`; names compare case-insensitively.

**Rule suites (read-only)**: `github_list_rule_suites` (filters `ref`, `time_period`, `actor_name`, `rule_suite_result`, `per_page`, `page`; client-side `after_sha`/`head_sha`, which scans up to 500 recent suites) and `github_get_rule_suite` (each rule's source, type, enforcement, result, details). Discover them with "rule suite", "ruleset insights", "bypass" or "merge audit" to audit bypasses and who merged what.

**Adding an identity**: edit the TOML (or add an env file). The map reloads when the file's mtime changes; no restart needed. A missing map file means no identities (default behaviour).

**Fail closed**: a mapped repo never silently runs as the owner. A missing or unreadable env file, an env file without `GITHUB_TOKEN`, or (for commits) a missing signing key or author name/email produces a tool error. An invalid map file (bad TOML, `env_file` not a string, `repos` not a list of strings) makes every identity lookup, and so every push, commit and repo-scoped API call, return a tool error until the file is fixed, because the server cannot tell which repos were meant to be mapped. Error messages name the problem, never secret values.

**Which identity served a call**: `git_commit` and authenticated `git_push` results contain an `identity: <name>` line, and every identity use is logged at info level (names only, never tokens).

**Precedence**
- Push token: the identity for the push URL's repo, then its owner, then the default identity; then, only while `[policy] strict` is off, the `GITHUB_TOKEN` environment variable. The repo `.env` and `gh auth token` are no longer read. In strict mode no identity means a `NO_AGENT_IDENTITY` refusal. The identity follows the push URL, not `origin`: a push to a fork or second remote uses the identity mapped to that URL's repo, or none.
- Commit signing key: explicit `gpg_key_id`, then identity key, then `GPG_SIGNING_KEY`, then `user.signingkey`. Author/committer come from the identity unless `author` is passed. While an identity is active the server does not write any key or user name/email into the repo config.
- GitHub API tools: when `repo_owner`/`repo_name` match a mapped repo, the identity token is used instead of `GITHUB_TOKEN`.

**GitHub App identities**: instead of `env_file`, an identity can use a GitHub App (set exactly one source):

```toml
[identities.ai-github-bot]
app_id = 123456
private_key_file = "~/.config/mcp-git/ai-github-bot.pem"   # chmod 600 (a group/world-accessible key is refused: IDENTITY_UNAVAILABLE)
installation_id = 7890123        # optional; looked up per owner/repo when omitted
gpg_key = "ABCD1234"             # commit attribution, required for git_commit
author_name = "ai-github-bot[bot]"
author_email = "123456+ai-github-bot[bot]@users.noreply.github.com"
repos = ["MementoRC/roth_planner"]
```

The server signs a short-lived App JWT, finds the installation, and mints an installation token (cached, refreshed with under 5 minutes left). For a repo target the token is restricted to that one repository. If the App is not installed, or the installation is suspended, the call is refused with `NO_AGENT_IDENTITY`; a rate limit or API failure is `IDENTITY_UNAVAILABLE`. GitHub API tools (through the credential broker) and git transport (`git push`, fetch, pull, clone, submodules, through the per-call credential helper) both support App identities. Editing `identities.toml` invalidates the cached App tokens and installation ids.

**Limits**: tag, merge, cherry-pick and rebase commits still use the default identity.

### Agent gate (shared policy, protected paths, protected branches)

Files live in `~/.config/agent-gate/` (override with `MCP_GIT_AGENT_GATE_DIR`):

| File | Written by | mcp-git |
|------|-----------|---------|
| `policy.toml` | the **owner, by hand** | reads only (reload keyed by inode, mtime and size); never writes it |
| `detected.toml` | **mcp-git only**, atomically (temp file + `os.replace`, file 0600, dir 0700) | add-only: repos found by the active-ruleset auto-detect, each with `detected_at` (UTC) |

```toml
# policy.toml (schema v1)
version = 1
[gated]
repos = ["owner/repo"]
ruleset_names = ["oracle-ruleset"]

[[protected]]
repo = "owner/repo"
mode = "deny"            # "deny" refuses; "flag" allows with a warning line + WARNING log
paths = [".github/workflows/**", "CODEOWNERS", "**/secrets/*.yml"]
```

**Effective gated set** (merge refusal): `identities.toml [policy] gated_repos` ∪ `policy.toml [gated].repos` ∪ `detected.toml` ∪ the live auto-detect; ruleset names are the union of both configs' lists. When auto-detect finds a gated repo it is recorded in `detected.toml`.

**Protected paths**: `git_commit` snapshots the index (`git write-tree`) and checks that tree (diff against `HEAD`, or `HEAD^` with `--amend`; renames count both sides, deletions included; a root amend also counts HEAD's paths) against the `[[protected]]` rules for the repo's slug. A `deny` match returns `PROTECTED_PATH_REFUSED` (up to 10 paths plus the count). When a rule applies, the commit is made from a private copy of exactly that tree (`GIT_INDEX_FILE`), so staging after the check cannot leak in; hooks, signing, `--amend` and the author/message options run as usual. If a pre-commit hook changes the tree, the paths it added are checked too: a protected one rolls HEAD back to where it was (compare-and-swap) and refuses, anything else is kept and the live index is synced when it is unchanged. The same check gives early feedback on `git_add`, `git_rm`, `git_restore` (with `source`), `git_apply` and `git_stash_pop`; `git_stash_pop` resolves `stash@{n}` to a SHA once, checks and applies that SHA, and drops the entry only if the selector still names it (otherwise nothing is dropped and the result says so). `git_commit` and `git_stash_pop` hold the gate lock across all of this. `git_merge`, `git_rebase`, `git_cherry_pick` and `git_continue` check the paths they bring in (merge: the commits `<source>` brings that HEAD lacks; rebase: the replayed commits plus the new base's commits; cherry-pick: each picked commit; continue: the staged index plus the commits still to replay) and fail closed if those paths cannot be determined. Merge and rebase count the incoming commits from the other side too, except commits already on this repo's `development` or `main` as GitHub reports them. There are no allow/exemption rules.

**Reviewed exemption is per rule**: a path protected by a rule for slug `A` is exempt only through `A`'s reviewed tips (GitHub `development`/`main`, from `git ls-remote`). Content reviewed in another slug `B` that the repo also matches never exempts it. Each rule is judged separately. For a path matched by a deny rule (`A`) and a flag rule (`B`): it is refused only if it is unreviewed in `A`, and it gets a warning only if it is unreviewed in `B`. A flag rule never causes a refusal. With two deny rules, the path is refused if it is unreviewed in either slug. This holds for the incoming range, the merge-tree result and the post-rebase/cherry-pick content check. The exemption follows ancestry of the original commits, so a reviewed commit that was replayed under a new SHA (rebased, cherry-picked, re-signed) counts as unreviewed and is refused. This is deliberate, since matching by patch-id or content could be forged. Merge, rebase or cherry-pick the reviewed commit itself.

**Minimum git** when `[[protected]]` rules apply to the repo: **2.38** for `git_merge`, `git_rebase` and `git_continue`, because the merge check previews the result with `git merge-tree --write-tree`. `git_cherry_pick` needs **2.40**, because it previews each pick with `merge-tree --merge-base=<commit>`. An older git, or one whose version cannot be read, is refused with `PROTECTED_PATH_REFUSED` and a hint naming the minimum. The version is probed once per process. Repos without rules are unaffected. The pixi environments ship conda-forge `git >=2.40`, and `pixi run` puts it first on `PATH`, so the refusal is only a safety net. At startup the HTTP server writes one line to stderr (the journal) naming the git it uses, its version and its path.

**Gate lock**: while rules apply, every gated tool holds a repository lock across its check, the operation and any post-check. The lock is an in-process re-entrant lock per repository plus `flock` on `<git-common-dir>/mcp-git-gate.lock`, which all worktrees and mcp-git processes share. A wait longer than 30s refuses with `GATE_LOCK_TIMEOUT`, and an unusable lock file refuses with `GATE_LOCK_UNAVAILABLE`. Inside the lock `git_rebase` re-checks that `branch` (or HEAD) still points at the checked SHA, and `git_merge` re-checks HEAD. If either has moved, the tool refuses. The lock file is never deleted. Plain `git` processes run outside mcp-git take no lock and are not stopped by it.

**HEAD-moving tools** get the same check: `git_reset` (with a target), `git_checkout`, `git_create_branch` (checking out a start point), `git_branch_update` and `git_worktree_add` (any start point; the paths differing from HEAD count too). The target is resolved to a SHA once and that SHA is what runs (option-like refs are rejected). The incoming commits are `<target> --not HEAD <reviewed tips>`, where the reviewed tips are GitHub's `development`/`main` (read via ls-remote; local refs are never trusted). A protected path is exempt only when its entry in the target equals the entry in a reviewed tip (content, not commit name); a failed lookup exempts nothing. `git_submodule_update` is not gated: it moves only the submodule's own checkout, never the superproject's HEAD, a branch or its index; a changed gitlink reaches the superproject only through `git_add`/`git_commit`, which check it. `git_worktree_move` is likewise not gated: it relocates an existing linked worktree (untracked and ignored files and the branch checkout intact) without changing any HEAD or ref; `force=true` is needed for a locked worktree, and `repo_path` must be a worktree of the same repository as `worktree_path`.

**Strict reader**: each `[[protected]]` rule needs a non-empty `paths` list; `version` must be the integer `1` (`1.0`, `true` and `"1"` are refused); a glob that is absolute (leading `/`), starts with `~` or has a `..` segment is refused at load; `.` and empty segments are dropped (`./src/**` becomes `src/**`, `a//b` becomes `a/b`) and a glob left empty (`.`, `./`, `//`) is refused. A gate path that exists but is not a directory (`NotADirectoryError`) refuses like an unreadable file instead of counting as missing. `policy.toml` and `detected.toml` are re-read when the inode changes as well as the mtime or size, so an atomic replace with identical size and mtime is still picked up.

**Hook environment**: `git_commit`, `git_push`, `git_pull`, `git_merge`, `git_rebase`, `git_cherry_pick` and the `git_continue` paths (rebase, merge, cherry-pick) run hooks with the server's `PATH` prefixed (first match wins) by: the absolute, existing entries of `MCP_GIT_HOOK_PATH` (`os.pathsep`-separated); the `bin` dirs of the repo's installed pixi envs (`<root>/.pixi/envs/<env>/bin`, when `pixi.toml` or `[tool.pixi` in `pyproject.toml` exists), in the order `default`, `dev`, `quality`, then the remaining envs by name, or only the envs named in `MCP_GIT_HOOK_PIXI_ENV` (comma-separated) when set; `<root>/.venv/bin`; `~/.pixi/bin`; `~/.local/bin`. A linked worktree uses its own root first and the main worktree's `.pixi` as a fallback. Nothing is executed or installed to compute this. When a hook fails because a tool is missing (`not found`, `Did you forget to activate`, `cannot exec`), those tools return `HOOK_ENV_MISSING_TOOL` with the prefixes they tried instead of the generic failure message. Identity and credential environment variables are never replaced, only `PATH` is extended. The server's own pixi/conda activation (`PIXI_*`, `CONDA_*`, its env `bin` dirs on `PATH`) is removed before the repo paths are prepended. `git am` is not exposed.

**Globs** are gitignore-style, repo-relative POSIX paths, anchored at the repo root: `*`, `?` and `[...]` never cross `/`; `**` as a whole segment matches any number of directories (`a/**/b`, `**/x`, `a/**`); a pattern matching a directory covers everything beneath it; `!` negation is rejected. Use `**/name` to match at any depth.

**Repo slug**: from `origin`, else the branch's push remote; https, `ssh://` and scp-like URLs and `insteadOf` rewrites are handled, and a linked worktree resolves through its common dir.

**Fail closed**: a `policy.toml` that fails to parse, has unknown keys or wrong types makes every gated/protected decision refuse with "agent-gate policy unreadable" (a missing file means no shared rules). If the slug cannot be resolved while any `[[protected]]` rule exists, protected checks refuse. A missing or zero-length `detected.toml` is "no change". One that exists but cannot be loaded (unreadable, truncated or corrupt TOML, bad schema) keeps the last good in-memory set; with no good set (for example right after a restart) the merge gate refuses with `DETECTED_GATE_UNREADABLE` and a hint naming the file, and mcp-git does not overwrite it. Repair or delete the file to recover.

**Mixed hosts** (non-strict): when a git call would carry a per-call GitHub credential, it also refuses (`MIXED_HOST_REFUSED`, naming the host only) if the same operation contacts a non-GitHub HTTPS host, for example a GitLab submodule. The grant resets inherited credential helpers, so that host would otherwise fail later with git's own auth error. Run the operation separately per host. SSH, `file` and local URLs, and operations with no grant, are unchanged. Strict mode already refuses non-GitHub transport.

**App tokens are not actor-checked**: the owner-login check (`GET /user`) skips GitHub App installation tokens. They are minted from an owner-configured App, so the actor is the App's bot, never the owner's account; no slug check is done either, on purpose.

**Break-glass** is the owner's: edit `policy.toml` by hand (board `oracle-git-configuration`). Agents cannot change it.

**No direct push to `development` or `main`** (all repos, all identities): `git_push` returns `PROTECTED_BRANCH_PUSH_REFUSED` for an explicit branch, any refspec (`src:dst`, `+src:dst`, `HEAD:main`, `:main`), `delete=True`, force variants, wildcard destinations that can match, option-like targets such as `--all`/`--mirror`, and a bare push from a local `main`/`development`. Open a PR to `development` (development PRs to `main`).

### Usage with Claude Desktop

Add this to your `claude_desktop_config.json`:

<details>
<summary>Using uvx</summary>

```json
"mcpServers": {
  "git": {
    "command": "uvx",
    "args": ["mcp-server-git", "--repository", "path/to/git/repo"]
  }
}
```
</details>

<details>
<summary>Using docker</summary>

* Note: replace '/Users/username' with the a path that you want to be accessible by this tool

```json
"mcpServers": {
  "git": {
    "command": "docker",
    "args": ["run", "--rm", "-i", "--mount", "type=bind,src=/Users/username,dst=/Users/username", "mcp/git"]
  }
}
```
</details>

<details>
<summary>Using pip installation</summary>

```json
"mcpServers": {
  "git": {
    "command": "python",
    "args": ["-m", "mcp_server_git", "--repository", "path/to/git/repo"]
  }
}
```
</details>

### Usage with VS Code

For quick installation, use one of the one-click install buttons below...

[![Install with UV in VS Code](https://img.shields.io/badge/VS_Code-UV-0098FF?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=git&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22mcp-server-git%22%5D%7D) [![Install with UV in VS Code Insiders](https://img.shields.io/badge/VS_Code_Insiders-UV-24bfa5?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=git&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22mcp-server-git%22%5D%7D&quality=insiders)

[![Install with Docker in VS Code](https://img.shields.io/badge/VS_Code-Docker-0098FF?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=git&config=%7B%22command%22%3A%22docker%22%2C%22args%22%3A%5B%22run%22%2C%22--rm%22%2C%22-i%22%2C%22--mount%22%2C%22type%3Dbind%2Csrc%3D%24%7BworkspaceFolder%7D%2Cdst%3D%2Fworkspace%22%2C%22mcp%2Fgit%22%5D%7D) [![Install with Docker in VS Code Insiders](https://img.shields.io/badge/VS_Code_Insiders-Docker-24bfa5?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=git&config=%7B%22command%22%3A%22docker%22%2C%22args%22%3A%5B%22run%22%2C%22--rm%22%2C%22-i%22%2C%22--mount%22%2C%22type%3Dbind%2Csrc%3D%24%7BworkspaceFolder%7D%2Cdst%3D%2Fworkspace%22%2C%22mcp%2Fgit%22%5D%7D&quality=insiders)

For manual installation, add the following JSON block to your User Settings (JSON) file in VS Code. You can do this by pressing `Ctrl + Shift + P` and typing `Preferences: Open Settings (JSON)`.

Optionally, you can add it to a file called `.vscode/mcp.json` in your workspace. This will allow you to share the configuration with others.

> Note that the `mcp` key is not needed in the `.vscode/mcp.json` file.

```json
{
  "mcp": {
    "servers": {
      "git": {
        "command": "uvx",
        "args": ["mcp-server-git"]
      }
    }
  }
}
```

For Docker installation:

```json
{
  "mcp": {
    "servers": {
      "git": {
        "command": "docker",
        "args": [
          "run",
          "--rm",
          "-i",
          "--mount", "type=bind,src=${workspaceFolder},dst=/workspace",
          "mcp/git"
        ]
      }
    }
  }
}
```

### Usage with [Zed](https://github.com/zed-industries/zed)

Add to your Zed settings.json:

<details>
<summary>Using uvx</summary>

```json
"context_servers": [
  "mcp-server-git": {
    "command": {
      "path": "uvx",
      "args": ["mcp-server-git"]
    }
  }
],
```
</details>

<details>
<summary>Using pip installation</summary>

```json
"context_servers": {
  "mcp-server-git": {
    "command": {
      "path": "python",
      "args": ["-m", "mcp_server_git"]
    }
  }
},
```
</details>

## Debugging

You can use the MCP inspector to debug the server. For uvx installations:

```
npx @modelcontextprotocol/inspector uvx mcp-server-git
```

Or if you've installed the package in a specific directory or are developing on it:

```
cd path/to/servers/src/git
npx @modelcontextprotocol/inspector uv run mcp-server-git
```

Running `tail -n 20 -f ~/Library/Logs/Claude/mcp*.log` will show the logs from the server and may
help you debug any issues.

## Development

If you are doing local development, there are two ways to test your changes:

1. Run the MCP inspector to test your changes. See [Debugging](#debugging) for run instructions.

2. Test using the Claude desktop app. Add the following to your `claude_desktop_config.json`:

### Docker

```json
{
  "mcpServers": {
    "git": {
      "command": "docker",
      "args": [
        "run",
        "--rm",
        "-i",
        "--mount", "type=bind,src=/Users/username/Desktop,dst=/projects/Desktop",
        "--mount", "type=bind,src=/path/to/other/allowed/dir,dst=/projects/other/allowed/dir,ro",
        "--mount", "type=bind,src=/path/to/file.txt,dst=/projects/path/to/file.txt",
        "mcp/git"
      ]
    }
  }
}
```

### UVX
```json
{
"mcpServers": {
  "git": {
    "command": "uv",
    "args": [
      "--directory",
      "/<path to mcp-servers>/mcp-servers/src/git",
      "run",
      "mcp-server-git"
    ]
  }
}
```

## Build

Docker build:

```bash
cd src/git
docker build -t mcp/git .
```

## License

This MCP server is licensed under the MIT License. This means you are free to use, modify, and distribute the software, subject to the terms and conditions of the MIT License. For more details, please see the LICENSE file in the project repository.
