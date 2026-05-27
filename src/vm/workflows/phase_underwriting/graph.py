"""Phase Underwriting graph — 8-node linear pipeline implementing claim §1(b).

    START → u1_collect_inputs → u2_validate_inputs → u3_fetch_external_credit
          → u4_check_age_floor → u5_compute_threshold → u6_apply_floors_caps
          → u7_mint_or_update_facility → u8_emit_initial_limit_event → END

Errors short-circuit to END so the audit chain reflects exactly which
gate refused the underwriting.
"""

from __future__ import annotations

from typing import Literal

from langgraph.graph import END, StateGraph

from vm.workflows.phase_underwriting.nodes.underwrite import (
    u1_collect_inputs,
    u2_validate_inputs,
    u3_fetch_external_credit,
    u4_check_age_floor,
    u5_compute_threshold,
    u6_apply_floors_caps,
    u7_mint_or_update_facility,
    u8_emit_initial_limit_event,
)
from vm.workflows.phase_underwriting.state import UnderwritingState


def _route(state: UnderwritingState) -> Literal["continue", "stop"]:
    return "stop" if state.get("error") else "continue"


def build_phase_underwriting_graph():
    g: StateGraph = StateGraph(UnderwritingState)

    g.add_node("u1_collect_inputs",          u1_collect_inputs)
    g.add_node("u2_validate_inputs",         u2_validate_inputs)
    g.add_node("u3_fetch_external_credit",   u3_fetch_external_credit)
    g.add_node("u4_check_age_floor",         u4_check_age_floor)
    g.add_node("u5_compute_threshold",       u5_compute_threshold)
    g.add_node("u6_apply_floors_caps",       u6_apply_floors_caps)
    g.add_node("u7_mint_or_update_facility", u7_mint_or_update_facility)
    g.add_node("u8_emit_initial_limit_event", u8_emit_initial_limit_event)

    g.set_entry_point("u1_collect_inputs")
    for src, dst in [
        ("u1_collect_inputs",        "u2_validate_inputs"),
        ("u2_validate_inputs",       "u3_fetch_external_credit"),
        ("u3_fetch_external_credit", "u4_check_age_floor"),
        ("u4_check_age_floor",       "u5_compute_threshold"),
        ("u5_compute_threshold",     "u6_apply_floors_caps"),
        ("u6_apply_floors_caps",     "u7_mint_or_update_facility"),
        ("u7_mint_or_update_facility", "u8_emit_initial_limit_event"),
    ]:
        g.add_conditional_edges(src, _route, {"continue": dst, "stop": END})

    g.add_edge("u8_emit_initial_limit_event", END)

    return g.compile()


_GRAPH = None


def get_phase_underwriting_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_phase_underwriting_graph()
    return _GRAPH
