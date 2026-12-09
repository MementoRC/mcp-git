"""
Git Lean MCP Interface - 95% Context Reduction Implementation.

This module provides the lean MCP interface for the mcp-git server, reducing
context consumption from ~30k tokens to ~2k tokens through the 3-meta-tool pattern.

Architecture:
- Registers all 51 tools from git, github, and azure domains
- Exposes only 3 meta-tools: discover_tools, get_tool_spec, execute_tool
- Routes tool execution to appropriate handlers
- Applies intelligent token limiting to responses
"""

import inspect
import json
import logging
from collections.abc import Callable
from functools import wraps
from typing import Any, cast

from fastmcp import FastMCP

from mcp_server_git.config import config_manager
from mcp_server_git.identity import IdentityError, IdentityRefused, identity_scope
from mcp_server_git.identity.merge_gate import refuse_if_gated_merge_tool
from mcp_server_git.identity.owner_ops import refuse_if_owner_only_tool
from mcp_server_git.identity.refusal import unavailable
from mcp_server_git.utils.credential_helpers import credential_helper_health
from mcp_server_git.utils.redact import redact
from mcp_server_git.utils.tool_failure import ToolFailure

from ._envelope import build_tool_envelope
from ._error_hints import add_valid_parameters_hint
from .response_offloader import NEVER_OFFLOAD_TOOLS, ResponseOffloader
from .token_limiter import MCPTokenLimiter
from .tool_match import tool_matches

logger = logging.getLogger(__name__)


def _restore_failure(original: Any, processed: Any) -> Any:
    """Re-mark *processed* as a failure when *original* was a ToolFailure.

    Offloading and token limiting may replace the result with a plain str or
    a dict, which would drop the failure type and report false success.
    """
    if not isinstance(original, ToolFailure):
        return processed
    if isinstance(processed, str):
        return ToolFailure(processed)
    if isinstance(processed, dict):
        processed["success"] = False
        if not processed.get("error"):
            processed["error"] = processed.get("summary") or str(original)[:500]
    return processed


class ToolDefinition:
    """Tool definition with metadata for lean MCP registry.

    Args:
        name: Unique tool identifier.
        implementation: Callable that executes the tool.
        description: Human-readable description shown in discovery.
        schema: JSON Schema dict describing the tool's parameters.
        domain: Tool domain (``"git"``, ``"github"``, ``"azure"``).
        complexity: Complexity tier (``"core"``, ``"focused"``, ``"advanced"``).
        examples: Optional list of example invocations.
        relative_path_params: Names of ``*path*`` parameters that should be
            treated as repo-relative instead of filesystem-absolute.  Empty
            paths and ``..`` traversal components are still rejected.
            Example: ``{"path"}`` for ``git_submodule_add`` — gitmodules(5)
            requires relative paths in ``.gitmodules``.
    """

    def __init__(
        self,
        name: str,
        implementation: Callable,
        description: str,
        schema: dict[str, Any],
        domain: str = "general",
        complexity: str = "focused",
        examples: list[dict[str, Any]] | None = None,
        relative_path_params: set[str] | None = None,
        keywords: tuple[str, ...] = (),
        requires_owner: bool = False,
        merges_pr: bool = False,
    ):
        """Initialize a ToolDefinition.

        Args:
            name: Tool name (used as registry key).
            implementation: Callable that executes the tool.
            description: Human-readable description.
            schema: JSON Schema for parameters.
            domain: "git", "github", "azure", or "general".
            complexity: "core", "focused", "advanced", or "comprehensive".
            examples: Optional usage examples.
            relative_path_params: Set of parameter names whose path-shaped
                values are intentionally allowed to be relative. Used by
                _validate_path_parameters to exempt parameters that are
                semantically repo-relative by git convention (e.g. the
                "path" parameter on git_submodule_add per gitmodules(5);
                issue #168). Defaults to None (no exemptions).
            keywords: Extra discover_tools search terms (#355).
            requires_owner: The GitHub operation needs owner/admin rights.
                The dispatch refuses it with ``OWNER_OPERATION_REFUSED``
                before any request (#362).
            merges_pr: The tool can merge a PR or enable auto-merge. The
                dispatch refuses it with ``GATED_REPO_MERGE_REFUSED`` on an
                oracle-gated repo before any merge request.
        """
        self.requires_owner = requires_owner
        self.merges_pr = merges_pr
        self.keywords = tuple(keywords)
        self.name = name
        self.implementation = implementation
        self.description = description
        self.schema = schema
        self.domain = domain
        self.complexity = complexity
        self.examples = examples or []
        # Parameters listed here bypass the "must be absolute" path check.
        # They still reject ".." and empty strings to prevent traversal.
        self.relative_path_params: set[str] = relative_path_params or set()


class GitLeanInterface:
    """
    Lean MCP interface for mcp-git server providing 95%+ context reduction.

    Implements the 3-meta-tool pattern:
    - discover_tools(): Dynamic tool discovery with filtering
    - get_tool_spec(): On-demand schema retrieval
    - execute_tool(): Unified tool execution

    Registers all 51 tools across git, github, and azure domains.
    """

    def __init__(
        self,
        git_service: Any,
        github_service: Any,
        azure_service: Any,
        app_name: str = "mcp-git-lean",
        version: str = "0.1.0",
        token_limiter: MCPTokenLimiter | None = None,
    ):
        """
        Initialize lean MCP interface.

        Args:
            git_service: Git operations service
            github_service: GitHub API service
            azure_service: Azure DevOps service
            app_name: FastMCP application name
            version: Application version
            token_limiter: Token limiting configuration
        """
        self.git_service = git_service
        self.github_service = github_service
        self.azure_service = azure_service
        self.app_name = app_name
        self.app = FastMCP(
            app_name,
            version=version,
            instructions=(
                "MCP server for Git, GitHub, and Azure DevOps operations. "
                "Issues: https://github.com/MementoRC/mcp-git/issues"
            ),
        )
        if token_limiter is None:
            _settings = config_manager.get_current_settings()
            token_limiter = MCPTokenLimiter(
                default_limit=_settings.unknown_token_limit,
                operation_limits=_settings.operation_limits,
            )
        self.token_limiter = token_limiter
        self.response_offloader = ResponseOffloader(token_limiter=self.token_limiter)

        # Tool registry
        self.tool_registry: dict[str, ToolDefinition] = {}

        # Schema cache for performance optimization
        self._schema_cache: dict[str, dict[str, Any]] = {}

        # Build tool registry
        self._build_tool_registry()

        # Setup the 3 meta-tools
        self._setup_meta_tools()

        logger.info(
            f"Git Lean MCP interface initialized: {len(self.tool_registry)} tools registered"
        )

    def _build_tool_registry(self):
        """Build tool registry with all git, github, and azure tools."""
        # Import registration function
        from .tool_registry import register_all_tools

        # Register all tools
        register_all_tools(
            self, self.git_service, self.github_service, self.azure_service
        )

    def register_tool(self, tool_def: ToolDefinition):
        """Register a tool in the registry."""
        # Wrap implementation with token limiting
        wrapped_impl = self._wrap_tool(tool_def.implementation, tool_def.name)
        tool_def.implementation = wrapped_impl

        self.tool_registry[tool_def.name] = tool_def

        # Cache the schema for performance
        self._schema_cache[tool_def.name] = tool_def.schema

        logger.debug(
            f"Registered tool: {tool_def.name} ({tool_def.domain}/{tool_def.complexity})"
        )

    def _validate_path_parameters(
        self,
        parameters: dict[str, Any],
        relative_path_params: set[str] | None = None,
    ) -> None:
        """
        Reject relative paths to prevent CWD confusion between client and server.

        MCP servers resolve paths relative to their process CWD, not Claude Code's
        working directory. This causes cross-repository pollution when using ".".

        Parameters listed in *relative_path_params* are exempted from the
        "must be absolute" requirement (git submodule paths are repo-relative by
        git's own convention — see gitmodules(5)).  Traversal via ".." and empty
        strings are still rejected for all parameters.

        Note: paths such as ``./lib/submod`` or ``lib//submod`` are NOT
        normalised here — git canonicalises them downstream; we only enforce
        no-``..`` components and non-empty values.

        Args:
            parameters: Dictionary of tool parameters
            relative_path_params: Parameter names that are allowed to be relative.

        Raises:
            ValueError: If any path parameter fails validation
        """
        exempt = relative_path_params or set()
        for param_name, param_value in parameters.items():
            # Only validate string parameters whose name contains "path".
            # Non-path params (e.g. branch_name, commit_message, url) and
            # non-string values (e.g. int IDs, bools) are ignored.
            if "path" not in param_name.lower() or not isinstance(param_value, str):
                continue

            # Always reject empty strings and ".." traversal components,
            # even for exempt parameters.
            if not param_value or ".." in param_value.split("/"):
                raise ValueError(
                    f"Invalid path '{param_value}': empty paths and '..' "
                    f"traversal components are not allowed."
                )

            # Exempt parameters may be repo-relative (e.g. submodule paths
            # per gitmodules(5)); all other path params must be absolute.
            if param_name not in exempt and not param_value.startswith("/"):
                raise ValueError(
                    f"Relative path '{param_value}' not supported. MCP servers "
                    f"resolve paths relative to their process CWD, not Claude "
                    f"Code's working directory. Use absolute path instead."
                )

    def _process_result(self, result: Any, tool_name: str) -> Any:
        """Offload or token-limit *result*, preserving ToolFailure status."""
        if tool_name in NEVER_OFFLOAD_TOOLS:
            return result
        processed = result
        offloaded = False
        if self.response_offloader and self.response_offloader.should_offload(
            result, tool_name
        ):
            try:
                processed = self.response_offloader.offload(result, tool_name)
                offloaded = True
            except Exception:
                logger.warning(
                    f"Offload failed for {tool_name}, falling back to truncation"
                )
        if not offloaded:
            processed = self.token_limiter.limit_response(result, tool_name)
        return _restore_failure(result, processed)

    def _wrap_tool(self, tool_func: Callable, tool_name: str) -> Callable:
        """Wrap tool function with response offloading, token limiting, and error handling."""
        is_async = inspect.iscoroutinefunction(tool_func)

        if is_async:

            @wraps(tool_func)
            async def async_wrapper(*args, **kwargs):
                try:
                    result = await tool_func(*args, **kwargs)
                    return self._process_result(result, tool_name)
                except Exception as e:
                    logger.error(f"Error in {tool_name}: {e}")
                    return {
                        "error": redact(str(e)),
                        "tool": tool_name,
                        "success": False,
                    }

            return async_wrapper
        else:

            @wraps(tool_func)
            def sync_wrapper(*args, **kwargs):
                try:
                    result = tool_func(*args, **kwargs)
                    return self._process_result(result, tool_name)
                except Exception as e:
                    logger.error(f"Error in {tool_name}: {e}")
                    return {
                        "error": redact(str(e)),
                        "tool": tool_name,
                        "success": False,
                    }

            return sync_wrapper

    def _setup_meta_tools(self):
        """Setup the 3 meta-tools for dynamic discovery."""
        from .meta_tools import setup_meta_tools

        setup_meta_tools(self)

    def get_app(self) -> FastMCP:
        """Get the FastMCP application instance."""
        return self.app

    async def execute_tool_direct(
        self, tool_name: str, parameters: dict[str, Any]
    ) -> dict[str, Any]:
        """Execute a tool directly without going through FastMCP protocol.

        Used by HTTP transport for direct programmatic tool invocation.

        Args:
            tool_name: Name of the tool to execute
            parameters: Tool parameters

        Returns:
            Dictionary containing:
            - tool: Tool name
            - status: "success" or "error"
            - result: Tool execution result (on success)
            - error: Error message (on failure)
            - valid_parameters: Accepted parameter names, present only when
              ``error`` reports an unexpected keyword argument (issue #227
              Part 2), mirroring the ``execute_tool`` MCP path.
        """
        if tool_name not in self.tool_registry:
            return {
                "error": f"Tool '{tool_name}' not found",
                "available_tools": list(self.tool_registry.keys()),
            }

        tool_def = self.tool_registry[tool_name]

        # Coerce string parameters to dict (clients may send JSON string)
        if isinstance(parameters, str):
            raw_parameters = cast(str, parameters)
            try:
                parameters = json.loads(parameters)
            except json.JSONDecodeError:
                return {
                    "tool": tool_name,
                    "status": "error",
                    "error": f"Parameters must be a JSON object, got unparseable string: {raw_parameters[:100]}",
                }

        try:
            # Validate path parameters (pass per-tool exemption set)
            self._validate_path_parameters(
                parameters, relative_path_params=tool_def.relative_path_params
            )

            # Execute tool
            try:
                with identity_scope(parameters):
                    refuse_if_owner_only_tool(tool_name, tool_def.requires_owner)
                    await refuse_if_gated_merge_tool(tool_def.merges_pr)
                    if inspect.iscoroutinefunction(tool_def.implementation):
                        result = await tool_def.implementation(**parameters)
                    else:
                        result = tool_def.implementation(**parameters)
            except IdentityRefused as refusal:
                result = refusal.as_failure()
            except IdentityError as exc:
                result = unavailable(exc).as_failure()

            # Every registered implementation is wrapped by _wrap_tool,
            # which catches exceptions -- including the TypeError for an
            # unexpected/removed keyword argument -- and returns an
            # error-shaped dict rather than raising. build_tool_envelope
            # (shared with the MCP execute_tool path's _build_envelope,
            # see meta_tools.py) promotes ANY error-shaped result to a
            # "status": "error" envelope, with a "valid_parameters" hint
            # when the failure is an unexpected/removed keyword argument
            # (issue #227 Part 2). Fixes issue #232, where only that
            # narrow unknown-kwarg case used to be promoted here and every
            # other error-shaped result was misreported as "success" with
            # the error buried in "result".
            schema = self._schema_cache.get(tool_name, tool_def.schema)
            return build_tool_envelope(tool_name, result, schema)
        except Exception as e:
            error_message = redact(str(e))
            envelope = {
                "tool": tool_name,
                "status": "error",
                "error": error_message,
            }
            schema = self._schema_cache.get(tool_name, tool_def.schema)
            return add_valid_parameters_hint(envelope, error_message, schema)

    def discover_tools(self, pattern: str = "") -> dict[str, Any]:
        """Discover available tools (direct method for HTTP transport)."""
        tools = []

        for name, tool_def in self.tool_registry.items():
            if not tool_matches(pattern, tool_def):
                continue

            tools.append(
                {
                    "name": name,
                    "description": tool_def.description,
                    "domain": tool_def.domain,
                    "complexity": tool_def.complexity,
                }
            )

        return {
            "available_tools": tools,
            "total_tools": len(self.tool_registry),
            "filtered_count": len(tools),
            "domains": {
                "git": len(
                    [t for t in self.tool_registry.values() if t.domain == "git"]
                ),
                "github": len(
                    [t for t in self.tool_registry.values() if t.domain == "github"]
                ),
                "azure": len(
                    [t for t in self.tool_registry.values() if t.domain == "azure"]
                ),
            },
            "context_saving": f"~{len(self.tool_registry) * 0.5}K tokens saved vs traditional MCP",
        }

    def get_tool_spec(self, tool_name: str) -> dict[str, Any]:
        """Get tool specification (direct method for HTTP transport)."""
        if tool_name not in self.tool_registry:
            return {
                "error": f"Tool '{tool_name}' not found",
                "available_tools": list(self.tool_registry.keys()),
            }

        tool_def = self.tool_registry[tool_name]
        return {
            "name": tool_name,
            "description": tool_def.description,
            "domain": tool_def.domain,
            "complexity": tool_def.complexity,
            "schema": tool_def.schema,
            "examples": tool_def.examples,
            "usage_note": f"Execute with: execute_tool('{tool_name}', parameters)",
        }

    def health_check(self) -> dict[str, Any]:
        """Perform health check on the lean MCP interface."""
        return {
            "interface_type": "lean_mcp",
            "tools_registered": len(self.tool_registry),
            "meta_tools": ["discover_tools", "get_tool_spec", "execute_tool"],
            "context_efficiency": "95%+ reduction vs traditional MCP",
            "token_limiter_enabled": self.token_limiter is not None,
            "domains": {
                "git": len(
                    [t for t in self.tool_registry.values() if t.domain == "git"]
                ),
                "github": len(
                    [t for t in self.tool_registry.values() if t.domain == "github"]
                ),
                "azure": len(
                    [t for t in self.tool_registry.values() if t.domain == "azure"]
                ),
            },
            # Informational (#303): stale helpers break system-git pushes.
            "credential_helpers": credential_helper_health(),
        }


def create_git_lean_interface(
    git_service: Any, github_service: Any, azure_service: Any, **kwargs
) -> FastMCP:
    """
    Factory function to create Git lean MCP interface.

    Args:
        git_service: Git operations service
        github_service: GitHub API service
        azure_service: Azure DevOps service
        **kwargs: Additional arguments for interface

    Returns:
        FastMCP application instance
    """
    interface = GitLeanInterface(git_service, github_service, azure_service, **kwargs)
    return interface.get_app()
