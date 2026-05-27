"""Phase C — close-the-loop ingest graph.

    START → c1_verify_signature → c1_idempotency_check
          → c1_lookup_auth → c2_drawdown_commit
          → c3_feature_refresh → c4_reunderwrite_optional → END

Errors and idempotency hits short-circuit to END via conditional edges
so the audit chain reflects exactly which step gated the run.
"""

from __future__ import annotations

from typing import Literal

from langgraph.graph import END, StateGraph

from vm.workflows.phase_c.nodes.steps import (
    c1_idempotency_check,
    c1_lookup_auth,
    c1_verify_signature,
    c2_drawdown_commit,
    c3_feature_refresh,
    c4_reunderwrite_optional,
)
from vm.workflows.phase_c.state import PhaseCState


def _route(state: PhaseCState) -> Literal["continue", "stop"]:
    if state.get("error") or state.get("is_duplicate_post"):
        return "stop"
    return "continue"


def build_phase_c_graph():
    g: StateGraph = StateGraph(PhaseCState)

    g.add_node("c1_verify_signature",     c1_verify_signature)
    g.add_node("c1_idempotency_check",    c1_idempotency_check)
    g.add_node("c1_lookup_auth",          c1_lookup_auth)
    g.add_node("c2_drawdown_commit",      c2_drawdown_commit)
    g.add_node("c3_feature_refresh",      c3_feature_refresh)
    g.add_node("c4_reunderwrite_optional", c4_reunderwrite_optional)

    g.set_entry_point("c1_verify_signature")

    for src, dst in [
        ("c1_verify_signature",  "c1_idempotency_check"),
        ("c1_idempotency_check", "c1_lookup_auth"),
        ("c1_lookup_auth",       "c2_drawdown_commit"),
        ("c2_drawdown_commit",   "c3_feature_refresh"),
        ("c3_feature_refresh",   "c4_reunderwrite_optional"),
    ]:
        g.add_conditional_edges(src, _route, {"continue": dst, "stop": END})

    g.add_edge("c4_reunderwrite_optional", END)

    return g.compile()


_GRAPH = None


def get_phase_c_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_phase_c_graph()
    return _GRAPH
