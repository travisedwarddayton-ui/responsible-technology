"""Phase D — cross-operator broadcast graph.

Topology — single entry, conditional fan-out on `event_type`, shared
fan-out + summary tail:

    START
      ↓
    event_router
      ├──[limit_changed]──▶ d1_limit_changed ─┐
      ├──[self_excluded]──▶ d2_self_excluded  ├─▶ fan_out_webhooks
      ├──[binding_revoked]▶ d3_binding_revoked│           ↓
      └──[denylist_changed]▶ d4_denylist_changed         summarise_broadcast
                                                              ↓
                                                             END

8 nodes total (1 entry + 4 event-specific + 2 shared + END).
"""

from __future__ import annotations

from typing import Literal

from langgraph.graph import END, StateGraph

from vm.workflows.phase_d.nodes.d_events import (
    d1_limit_changed,
    d2_self_excluded,
    d3_binding_revoked,
    d4_denylist_changed,
    fan_out_webhooks,
    summarise_broadcast,
)
from vm.workflows.phase_d.state import PhaseDState


def _event_entry(state: PhaseDState) -> PhaseDState:
    return {}


def _route_event(state: PhaseDState) -> Literal["d1", "d2", "d3", "d4"]:
    et = state.get("event_type")
    if et == "limit_changed":
        return "d1"
    if et == "self_excluded":
        return "d2"
    if et == "binding_revoked":
        return "d3"
    if et == "denylist_changed":
        return "d4"
    raise ValueError(
        f"phase_d event_router: unknown event_type {et!r}. "
        "Valid: limit_changed, self_excluded, binding_revoked, denylist_changed."
    )


def build_phase_d_graph():
    g: StateGraph = StateGraph(PhaseDState)

    g.add_node("event_entry",          _event_entry)
    g.add_node("d1_limit_changed",     d1_limit_changed)
    g.add_node("d2_self_excluded",     d2_self_excluded)
    g.add_node("d3_binding_revoked",   d3_binding_revoked)
    g.add_node("d4_denylist_changed",  d4_denylist_changed)
    g.add_node("fan_out_webhooks",     fan_out_webhooks)
    g.add_node("summarise_broadcast",  summarise_broadcast)

    g.set_entry_point("event_entry")
    g.add_conditional_edges("event_entry", _route_event, {
        "d1": "d1_limit_changed",
        "d2": "d2_self_excluded",
        "d3": "d3_binding_revoked",
        "d4": "d4_denylist_changed",
    })
    g.add_edge("d1_limit_changed",    "fan_out_webhooks")
    g.add_edge("d2_self_excluded",    "fan_out_webhooks")
    g.add_edge("d3_binding_revoked",  "fan_out_webhooks")
    g.add_edge("d4_denylist_changed", "fan_out_webhooks")
    g.add_edge("fan_out_webhooks",    "summarise_broadcast")
    g.add_edge("summarise_broadcast", END)

    return g.compile()


_GRAPH = None


def get_phase_d_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_phase_d_graph()
    return _GRAPH
