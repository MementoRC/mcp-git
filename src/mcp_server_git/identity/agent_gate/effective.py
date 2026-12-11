"""The effective gated set: identities.toml ∪ policy.toml ∪ detected.toml."""

from dataclasses import dataclass

from ..policy import gate_policy
from .detected import detected_repos
from .shared_policy import shared_policy

__all__ = ["EffectiveGate", "effective_gate"]


@dataclass(frozen=True)
class EffectiveGate:
    gated_repos: frozenset[str]
    gated_ruleset_names: frozenset[str]


def effective_gate() -> EffectiveGate:
    """Union of every configured gated repo and ruleset name.

    The live ruleset auto-detect is the fourth source; it needs the network and
    lives in :mod:`..merge_gate`.

    Raises:
        IdentityError: identities.toml is invalid.
        AgentGatePolicyError: policy.toml is unreadable (fail closed).
        DetectedGateError: detected.toml is damaged and no good set is in memory.
    """
    identities = gate_policy()
    shared = shared_policy()
    return EffectiveGate(
        identities.gated_repos | shared.gated_repos | detected_repos(),
        identities.gated_ruleset_names | shared.gated_ruleset_names,
    )
