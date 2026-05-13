"""Compiled LangGraph for `POST /v1/decisions/{event_id}/explain` (replay mode).

Topology is linear and fully deterministic — see `nodes.py` for the
node-by-node contract. Compile once per process; the result is a thread-
safe Runnable that the FastAPI handler invokes per request.

No checkpointer in REPLAY mode: there is no `audit.event_log` write to
tie a checkpoint to, so the trust-contract clause that says "checkpoint
writes in the same transaction as the audit append" doesn't apply here.
The replayable state lives in `credit.limit_event` + `audit.event_log`
themselves; LangGraph is the decoder, not the durable substrate.

LIVE mode (commit 4-ish) WILL have a checkpointer because that's where
intermediate decision state matters and the audit row is the anchor.
"""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from vm.decisions.nodes import (
    differential_check,
    load_audit_chain,
    load_contributing_rules,
    load_limit_event,
    load_winning_rule,
    render_notice,
    verify_chain_integrity,
    walk_carries,
    walk_cites,
    walk_governed_by,
)
from vm.decisions.state import ExplainState


def build_explain_graph():
    """Wire the ten nodes into a StateGraph and return the compiled runnable."""
    g = StateGraph(ExplainState)

    g.add_node("load_limit_event",         load_limit_event)
    g.add_node("load_audit_chain",         load_audit_chain)
    g.add_node("verify_chain_integrity",   verify_chain_integrity)
    g.add_node("load_winning_rule",        load_winning_rule)
    g.add_node("load_contributing_rules",  load_contributing_rules)
    g.add_node("walk_carries",             walk_carries)
    g.add_node("walk_cites",               walk_cites)
    g.add_node("walk_governed_by",         walk_governed_by)
    g.add_node("render_notice",            render_notice)
    g.add_node("differential_check",       differential_check)

    g.set_entry_point("load_limit_event")
    g.add_edge("load_limit_event",        "load_audit_chain")
    g.add_edge("load_audit_chain",        "verify_chain_integrity")
    g.add_edge("verify_chain_integrity",  "load_winning_rule")
    g.add_edge("load_winning_rule",       "load_contributing_rules")
    g.add_edge("load_contributing_rules", "walk_carries")
    g.add_edge("walk_carries",            "walk_cites")
    g.add_edge("walk_cites",              "walk_governed_by")
    g.add_edge("walk_governed_by",        "render_notice")
    g.add_edge("render_notice",           "differential_check")
    g.add_edge("differential_check",      END)

    return g.compile()


# Cache the compiled graph at module load. The compiled artifact is
# thread-safe (LangGraph guarantees this for stateless graphs without
# checkpointers); each `invoke()` runs over its own ExplainState.
_GRAPH = None


def get_explain_graph():
    """Return the cached compiled graph, building it on first call."""
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_explain_graph()
    return _GRAPH
