"""Shared agent-gate policy: ``policy.toml`` (owner) and ``detected.toml`` (mcp-git).

See README "Agent gate". The directory is ``~/.config/agent-gate/`` unless
``MCP_GIT_AGENT_GATE_DIR`` overrides it.
"""

from .detected import (
    DetectedGateError,
    detected_repos,
    record_detected,
    reset_detected,
)
from .effective import EffectiveGate, effective_gate
from .globs import matches_any, normalize_repo_path
from .paths import detected_path, gate_dir, policy_path
from .shared_policy import (
    AgentGatePolicyError,
    ProtectedRule,
    SharedPolicy,
    reset_shared_policy,
    shared_policy,
)

__all__ = [
    "AgentGatePolicyError",
    "DetectedGateError",
    "EffectiveGate",
    "ProtectedRule",
    "SharedPolicy",
    "detected_path",
    "detected_repos",
    "effective_gate",
    "gate_dir",
    "matches_any",
    "normalize_repo_path",
    "policy_path",
    "record_detected",
    "reset_detected",
    "reset_shared_policy",
    "shared_policy",
]
