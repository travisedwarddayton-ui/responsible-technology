"""Compiled regulatory-governor graph (ADR-018).

Topology — one linear core that every trigger flows through:

    load_person
        ↓
    load_facility
        ↓
    load_rules                   ← reads :Rule subgraph for jurisdiction
        ↓
    load_features                ← reads only the features rules need
        ↓
    load_compliance              ← cheap derivation from `person`
        ↓
    load_bindings                ← vm_platform read
        ↓
    compute_artifact             ← stamp rule_versions_hash + id
        ↓
    regulate_tier1
        ↓
    regulate_tier2
        ↓
    resolve_outcome
        ↓
    compute_effects              ← project decision into typed plan
        ↓
    render_disclosure
        ↓
    emit_audit_trail             ← hash-chain row (skipped on dry-run)
        ↓
    commit_effects               ← writes (skipped on dry-run)
        ↓
    propagate                    ← stub until C19
        ↓
    END

The graph compiles once per process (thread-safe per LangGraph's
stateless-compile guarantees). One singleton per worker.

The `regulate` convenience function is the one-call invoke for tests
and the eventual entry-point wiring; the router layer is free to
invoke the graph directly with a pre-built state instead.
"""

from __future__ import annotations

import threading
from typing import Any

from langgraph.graph import END, StateGraph

from vm.governor.artifact import compute_compiled_artifact_id
from vm.governor.nodes.effects import (
    commit_effects,
    compute_effects,
    emit_audit_trail,
    propagate,
    render_disclosure,
)
from vm.governor.nodes.loaders import (
    load_bindings,
    load_compliance,
    load_facility,
    load_features,
    load_person,
    load_rules,
)
from vm.governor.nodes.regulators import (
    regulate_tier1,
    regulate_tier2,
    resolve_outcome,
)
from vm.governor.state import GovernorState


def _compute_artifact_node(state: GovernorState) -> GovernorState:
    """Tiny graph-node wrapper around the artifact-id computation.

    Runs AFTER load_rules so the rule_versions_hash is computed
    against the exact rules that will be swept."""
    artifact_id, rvh = compute_compiled_artifact_id(rules=state.get("rules") or [])
    return {
        "compiled_artifact_id": artifact_id,
        "rule_versions_hash":   rvh,
    }


def build_governor_graph():
    """Wire 14 nodes into a StateGraph and compile."""
    g = StateGraph(GovernorState)

    g.add_node("load_person",         load_person)
    g.add_node("load_facility",       load_facility)
    g.add_node("load_rules",          load_rules)
    g.add_node("load_features",       load_features)
    g.add_node("load_compliance",     load_compliance)
    g.add_node("load_bindings",       load_bindings)
    g.add_node("compute_artifact",    _compute_artifact_node)
    g.add_node("regulate_tier1",      regulate_tier1)
    g.add_node("regulate_tier2",      regulate_tier2)
    g.add_node("resolve_outcome",     resolve_outcome)
    g.add_node("compute_effects",     compute_effects)
    g.add_node("render_disclosure",   render_disclosure)
    g.add_node("emit_audit_trail",    emit_audit_trail)
    g.add_node("commit_effects",      commit_effects)
    g.add_node("propagate",           propagate)

    g.set_entry_point("load_person")
    g.add_edge("load_person",       "load_facility")
    g.add_edge("load_facility",     "load_rules")
    g.add_edge("load_rules",        "load_features")
    g.add_edge("load_features",     "load_compliance")
    g.add_edge("load_compliance",   "load_bindings")
    g.add_edge("load_bindings",     "compute_artifact")
    g.add_edge("compute_artifact",  "regulate_tier1")
    g.add_edge("regulate_tier1",    "regulate_tier2")
    g.add_edge("regulate_tier2",    "resolve_outcome")
    g.add_edge("resolve_outcome",   "compute_effects")
    g.add_edge("compute_effects",   "render_disclosure")
    g.add_edge("render_disclosure", "emit_audit_trail")
    g.add_edge("emit_audit_trail",  "commit_effects")
    g.add_edge("commit_effects",    "propagate")
    g.add_edge("propagate",         END)

    return g.compile()


# Singleton compiled graph — same thread-safety as Phase B's decide
# graph. LangGraph stateless-compile guarantees thread-safety.
_GRAPH = None
_GRAPH_LOCK = threading.Lock()


def get_governor_graph():
    """Return the cached compiled graph, building on first call."""
    global _GRAPH
    if _GRAPH is None:
        with _GRAPH_LOCK:
            if _GRAPH is None:
                _GRAPH = build_governor_graph()
    return _GRAPH


def regulate(state_seed: GovernorState) -> GovernorState:
    """One-call invoke. Returns the FINAL state — the caller projects
    it via vm.governor.exits.*. Inside scoped_dsn(...) for per-person
    routing (caller's responsibility)."""
    return dict(get_governor_graph().invoke(state_seed))
