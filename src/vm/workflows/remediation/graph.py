"""Remediation LangGraph topology — entry → tier loop → END.

Topology (matches docs/remediation-langgraph-design.md §2):

    START
      ↓
    load_gap_analysis
      ↓
    extract_and_classify
      ↓
    prioritize_queue
      ↓
    tier_dispatcher  ────────────────────────────────┐
      ↓                                              │
    fan_out_workers                                  │
      ↓                                              │
    process_tier  (per-item subgraph executed        │
      ↓           serially over current_tier items)  │
    aggregate_results                                │
      ↓                                              │
    gate_tier_complete ──[more_in_tier]──────────────┤
      │     [next_tier] ────────────────────────────→┤
      │     [all_done]
      ↓
    open_pr_for_tier
      ↓
    summarize
      ↓
    END

The per-item subgraph (load_target_context → route_by_type →
routing_target → verify → gate_invariants → record_success/refine/
quarantine → emit_audit) is implemented as a Python loop inside
process_tier rather than as nested StateGraph branches, to keep the
LangGraph topology readable. The per-item semantics are identical.
A follow-up PR can split process_tier into Send()-based fan-out if
parallel item execution becomes load-bearing.
"""

from __future__ import annotations

import logging
from typing import Literal

from langgraph.graph import END, StateGraph

try:
    from langgraph.checkpoint.postgres import PostgresSaver
    HAS_PG_CHECKPOINTER = True
except ImportError:
    PostgresSaver = None
    HAS_PG_CHECKPOINTER = False

from vm.workflows.remediation.nodes.audit import (
    emit_audit,
    quarantine,
    record_success,
)
from vm.workflows.remediation.nodes.lifecycle import (
    aggregate_results,
    extract_and_classify,
    fan_out_workers,
    gate_tier_complete,
    load_gap_analysis,
    open_pr_for_tier,
    prioritize_queue,
    summarize,
    tier_dispatcher,
)
from vm.workflows.remediation.nodes.routing import (
    apply_change,
    doc_edit_node,
    human_review_node,
    load_target_context,
    mechanical_edit_node,
    qwen_proposal_node,
    route_by_type,
    schema_migration_node,
)
from vm.workflows.remediation.nodes.verify import (
    gate_invariants,
    refine_loop,
    verify,
)
from vm.workflows.remediation.state import RemediationState, WorkItem

log = logging.getLogger("vm.workflows.remediation")


# ─────────────────────────────────────────────────────────────────────
# Per-item subgraph as a single Python helper.
# ─────────────────────────────────────────────────────────────────────

_ROUTING_TARGETS = {
    "mechanical_edit": mechanical_edit_node,
    "code_proposal": qwen_proposal_node,
    "doc_edit": doc_edit_node,
    "schema_migration": schema_migration_node,
    "human_review": human_review_node,
}


def _run_per_item(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Drives one WorkItem through the per-item subgraph:

      load_target_context → route_by_type → routing_target → apply_change
      → verify → gate_invariants → (record_success | refine | quarantine)
      → emit_audit
    """
    wi = load_target_context(wi)

    while True:
        target = route_by_type(wi)
        routing_fn = _ROUTING_TARGETS[target]
        wi = routing_fn(wi, state)

        # human_review short-circuits — blocked items don't apply/verify.
        if wi.get("status") == "blocked":
            emit_audit(wi, state)
            return wi

        wi = apply_change(wi, state)
        wi = verify(wi, state)
        decision = gate_invariants(wi, state)

        if decision == "pass":
            wi = record_success(wi, state)
            emit_audit(wi, state)
            return wi
        if decision == "quarantine":
            wi = quarantine(wi, state)
            emit_audit(wi, state)
            return wi
        # refine — bump attempts and loop
        wi = refine_loop(wi, state)


# ─────────────────────────────────────────────────────────────────────
# process_tier: serialise the per-item subgraph over current tier's
# pending items.
# ─────────────────────────────────────────────────────────────────────


def process_tier(state: RemediationState) -> RemediationState:
    tier = state.get("current_tier")
    for wi in state.get("work_items", []):
        if wi.get("priority") != tier:
            continue
        if wi.get("status") != "in_progress":
            continue
        _run_per_item(wi, state)
    state.setdefault("audit_events", []).append(
        {"node": "process_tier", "tier": tier}
    )
    return state


# ─────────────────────────────────────────────────────────────────────
# Build
# ─────────────────────────────────────────────────────────────────────


def _gate_tier_complete_edge(state: RemediationState) -> Literal[
    "next_tier", "more_in_tier", "all_done"
]:
    return gate_tier_complete(state)


def build_remediation_graph(*, with_checkpointer: bool = False):
    g: StateGraph = StateGraph(RemediationState)

    g.add_node("load_gap_analysis", load_gap_analysis)
    g.add_node("extract_and_classify", extract_and_classify)
    g.add_node("prioritize_queue", prioritize_queue)
    g.add_node("tier_dispatcher", tier_dispatcher)
    g.add_node("fan_out_workers", fan_out_workers)
    g.add_node("process_tier", process_tier)
    g.add_node("aggregate_results", aggregate_results)
    g.add_node("open_pr_for_tier", open_pr_for_tier)
    g.add_node("summarize", summarize)

    g.set_entry_point("load_gap_analysis")

    g.add_edge("load_gap_analysis", "extract_and_classify")
    g.add_edge("extract_and_classify", "prioritize_queue")
    g.add_edge("prioritize_queue", "tier_dispatcher")
    g.add_edge("tier_dispatcher", "fan_out_workers")
    g.add_edge("fan_out_workers", "process_tier")
    g.add_edge("process_tier", "aggregate_results")

    g.add_conditional_edges(
        "aggregate_results",
        _gate_tier_complete_edge,
        {
            "more_in_tier": "fan_out_workers",
            "next_tier": "tier_dispatcher",
            "all_done": "open_pr_for_tier",
        },
    )

    g.add_edge("open_pr_for_tier", "summarize")
    g.add_edge("summarize", END)

    if with_checkpointer:
        if not HAS_PG_CHECKPOINTER:
            raise RuntimeError(
                "with_checkpointer=True but langgraph-checkpoint-postgres "
                "is not installed"
            )
        from vm.db.postgres import DATABASE_URL
        ck = PostgresSaver.from_conn_string(DATABASE_URL)
        return g.compile(checkpointer=ck)

    return g.compile()


_GRAPH = None


def get_remediation_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_remediation_graph()
    return _GRAPH
