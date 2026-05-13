"""Compiled LangGraph for the LIVE-mode decision path (ADR-015).

This is the auth-time decisioning surface: same `:Rule` subgraph the
REPLAY graph reads, but compiled into a forward-running graph that
produces the decision rather than explaining one after the fact.

Topology (linear, deterministic, no LLM anywhere):

    load_facility
        ↓
    compile_artifact      (rule_versions_hash + compiled_artifact_id)
        ↓
    evaluate              (Tier-1 + Tier-2 sweep, deterministic winner)
        ↓
    derive_response       (effect → AUTHORISE | DECLINE | DECLINE_WITH_REASON)
        ↓
    commit_decision       (no-op when simulate=True; otherwise writes
                            credit.limit_event + audit.event_log)
        ↓
    differential_check    (placeholder until C11+ rewires evaluate())
        ↓
    END

The graph is compiled once per process and reused — same thread-safety
posture as the explain graph. The connection-target indirection
(`vm.db.scoped_dsn`) makes per-person DB routing transparent to every
node.

Trust contract bindings:
  1. No LLM in any node.
  2. `commit_decision` writes credit.limit_event + audit.event_log in
     the same psycopg transaction (Evaluator.commit's existing contract).
  3. `rule_versions_hash` + `compiled_artifact_id` patch onto the
     limit_event row, making replay byte-identical.
  4. `simulate=True` is the safe dry-run primitive used by:
     - POST /v1/decisions/{event_id}/simulate    (analyst path)
     - i2c webhook shadow mode                   (commit 11+)
"""

from __future__ import annotations

import threading

from langgraph.graph import END, StateGraph

from vm.decisions.live_nodes import (
    commit_decision,
    compile_artifact,
    derive_response,
    differential_check,
    evaluate,
    load_facility,
)
from vm.decisions.state import DecideState


def build_decide_graph():
    """Wire the LIVE-mode nodes into a StateGraph and return a compiled runnable."""
    g = StateGraph(DecideState)

    g.add_node("load_facility",      load_facility)
    g.add_node("compile_artifact",   compile_artifact)
    g.add_node("evaluate",           evaluate)
    g.add_node("derive_response",    derive_response)
    g.add_node("commit_decision",    commit_decision)
    g.add_node("differential_check", differential_check)

    g.set_entry_point("load_facility")
    g.add_edge("load_facility",      "compile_artifact")
    g.add_edge("compile_artifact",   "evaluate")
    g.add_edge("evaluate",           "derive_response")
    g.add_edge("derive_response",    "commit_decision")
    g.add_edge("commit_decision",    "differential_check")
    g.add_edge("differential_check", END)

    return g.compile()


# Singleton compiled graph — same thread-safety reasoning as
# get_explain_graph(). LangGraph stateless-compile guarantees apply.
_GRAPH = None
_GRAPH_LOCK = threading.Lock()


def get_decide_graph():
    """Return the cached compiled decide graph, building on first call."""
    global _GRAPH
    if _GRAPH is None:
        with _GRAPH_LOCK:
            if _GRAPH is None:
                _GRAPH = build_decide_graph()
    return _GRAPH


# ── Singleton Evaluator (shared between LIVE graph + i2c router) ───────
# The graph nodes need a stable Evaluator to delegate to; instantiating
# one per request would re-load 1.5k rules from FalkorDB every time
# (3-5 seconds on cold cache). Module-level singleton; `reload_evaluator`
# below is the hot-path for `/v1/admin/rules/reload`.

_EVALUATOR = None
_EVAL_LOCK = threading.Lock()


def _get_singleton_evaluator():
    """Returns the warm Evaluator. First call loads rules from FalkorDB.

    Used by `live_nodes.evaluate` + `live_nodes.commit_decision` so the
    LIVE graph and the legacy `/v1/wallets/.../authorise` see the same
    rule set at decision time.
    """
    global _EVALUATOR
    if _EVALUATOR is None:
        with _EVAL_LOCK:
            if _EVALUATOR is None:
                from vm.evaluator import Evaluator
                from vm.evaluator.loader import load_rules
                from vm.features.cache import FeatureCache
                _EVALUATOR = Evaluator(
                    rules=load_rules(statuses=("active", "shadow")),
                    features=FeatureCache(),
                )
    return _EVALUATOR


def reload_evaluator() -> int:
    """Reload the singleton Evaluator from FalkorDB. Called by
    `/v1/admin/rules/reload` — same hot-deploy semantics the existing
    api.py reload uses."""
    global _EVALUATOR
    from vm.evaluator import Evaluator
    from vm.evaluator.loader import load_rules
    from vm.features.cache import FeatureCache
    with _EVAL_LOCK:
        _EVALUATOR = Evaluator(
            rules=load_rules(statuses=("active", "shadow")),
            features=FeatureCache(),
        )
    return len(_EVALUATOR.rules)
