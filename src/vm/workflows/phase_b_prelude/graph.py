"""Phase B prelude — 5 nodes wrapping the patent's B0-B4 with audit.

    START → b0_verify_hmac → b1_idempotency_check → b2_normalise_request
          → b3_resolve_binding → b4_db_scope → END

Each node short-circuits to END if it sets `state.error`. Idempotency
hits also short-circuit (the prior decision must be replayed, not re-
computed). All other nodes flow to the next.
"""

from __future__ import annotations

import logging
from typing import Literal

from langgraph.graph import END, StateGraph

from vm.workflows.phase_b_prelude.nodes.b0_hmac import b0_verify_hmac
from vm.workflows.phase_b_prelude.nodes.b1_idempotency import b1_idempotency_check
from vm.workflows.phase_b_prelude.nodes.b2_normalise import b2_normalise_request
from vm.workflows.phase_b_prelude.nodes.b3_resolve import b3_resolve_binding
from vm.workflows.phase_b_prelude.nodes.b4_db_scope import b4_db_scope
from vm.workflows.phase_b_prelude.state import PhaseBPreludeState

log = logging.getLogger("vm.workflows.phase_b_prelude")


def _short_circuit_or_continue(state: PhaseBPreludeState) -> Literal["continue", "stop"]:
    if state.get("error") or state.get("is_replay"):
        return "stop"
    return "continue"


def build_phase_b_prelude_graph():
    g: StateGraph = StateGraph(PhaseBPreludeState)

    g.add_node("b0_verify_hmac",        b0_verify_hmac)
    g.add_node("b1_idempotency_check",  b1_idempotency_check)
    g.add_node("b2_normalise_request",  b2_normalise_request)
    g.add_node("b3_resolve_binding",    b3_resolve_binding)
    g.add_node("b4_db_scope",           b4_db_scope)

    g.set_entry_point("b0_verify_hmac")

    # Each step branches: continue or stop. Stop = bail to END with
    # whatever state.error / is_replay we accumulated.
    for src, dst in [
        ("b0_verify_hmac",       "b1_idempotency_check"),
        ("b1_idempotency_check", "b2_normalise_request"),
        ("b2_normalise_request", "b3_resolve_binding"),
        ("b3_resolve_binding",   "b4_db_scope"),
    ]:
        g.add_conditional_edges(
            src,
            _short_circuit_or_continue,
            {"continue": dst, "stop": END},
        )

    g.add_edge("b4_db_scope", END)

    return g.compile()


_GRAPH = None


def get_phase_b_prelude_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_phase_b_prelude_graph()
    return _GRAPH
