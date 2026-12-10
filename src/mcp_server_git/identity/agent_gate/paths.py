"""Where the shared agent-gate files live (``MCP_GIT_AGENT_GATE_DIR``)."""

import os
from pathlib import Path

__all__ = ["DEFAULT_DIR", "ENV_VAR", "detected_path", "gate_dir", "policy_path"]

ENV_VAR = "MCP_GIT_AGENT_GATE_DIR"
DEFAULT_DIR = "~/.config/agent-gate"


def gate_dir() -> Path:
    """The agent-gate directory (env override, else ``~/.config/agent-gate``)."""
    return Path(os.environ.get(ENV_VAR) or DEFAULT_DIR).expanduser()


def policy_path() -> Path:
    """``policy.toml``: owner-written only; mcp-git never writes it."""
    return gate_dir() / "policy.toml"


def detected_path() -> Path:
    """``detected.toml``: written only by mcp-git (add-only)."""
    return gate_dir() / "detected.toml"
