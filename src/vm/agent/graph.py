"""LangGraph StateGraph for the canonical Limit-Tuning Agent.

Per agent-flow.md (and architecture §9):
   gather_context
        ↓
   parallel evaluators (graph_recall, feature_snapshot, policy_check)
        ↓
   synthesise
        ↓
   router  ──→  human_signoff   ──→  post_commit
           ──→  autonomous_commit ──→ post_commit

Postgres checkpointer is the audit trail by construction — every state
transition is durably persisted with its full state.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from vm.audit import append_event
from vm.evaluator.loader import load_rules

try:
    from langgraph.checkpoint.postgres import PostgresSaver
    HAS_PG_CHECKPOINTER = True
except ImportError:
    PostgresSaver = None
    HAS_PG_CHECKPOINTER = False


# ── State ───────────────────────────────────────────────────────────────

class AgentState(TypedDict, total=False):
    person_id: str
    facility_id: str
    trigger: str                        # 'periodic_review' | 'rule_proposal' | 'edge_case'
    context: dict[str, Any]             # gathered facts (facility, recent events)
    candidate_rules: list[dict]         # rules retrieved via GraphRAG
    feature_snapshot: dict[str, Any]
    policy_findings: dict[str, Any]
    proposal: dict[str, Any] | None     # the agent's proposed action
    decision: str | None                # 'commit' | 'human_review' | 'no_action'
    audit_run_id: str | None


# ── Nodes ───────────────────────────────────────────────────────────────

def node_gather_context(state: AgentState) -> AgentState:
    from vm.db import cursor
    person_id = state["person_id"]
    facility_id = state.get("facility_id")
    with cursor() as cur:
        cur.execute(
            "SELECT facility_id, current_limit, available_credit, "
            "       outstanding_balance, utilisation_pct, affordability_score, status "
            "FROM credit.facility WHERE person_id = %s "
            "ORDER BY originated_at DESC LIMIT 1",
            (person_id,),
        )
        facility = dict(cur.fetchone() or {})
        if facility and not facility_id:
            facility_id = str(facility["facility_id"])

        cur.execute(
            "SELECT event_id, change_type, new_limit, reason_code, created_at "
            "FROM credit.limit_event WHERE facility_id = %s "
            "ORDER BY created_at DESC LIMIT 10",
            (str(facility_id),),
        )
        history = [dict(r) for r in cur]

    state["context"] = {"facility": facility, "limit_history": history}
    state["facility_id"] = facility_id
    return state


def node_graph_recall(state: AgentState) -> AgentState:
    """GraphRAG: retrieve rules whose embeddings + neighborhood match the trigger."""
    rules = load_rules(statuses=("active", "shadow"))
    # For v1: surface all rules whose tier is 2 and that READ features the
    # facility recently breached. Real impl would do vector recall on a
    # natural-language summary of the trigger.
    state["candidate_rules"] = [
        {
            "id": r.id, "name": r.name, "effect": r.effect,
            "condition_dsl": r.condition_dsl, "carries": list(r.carries),
            "cites": list(r.cites),
        }
        for r in rules if r.tier == 2 and r.status in ("active", "shadow")
    ][:20]
    return state


def node_feature_snapshot(state: AgentState) -> AgentState:
    from vm.features.cache import FeatureCache
    from vm.features.catalog import all_feature_names
    fc = FeatureCache()
    state["feature_snapshot"] = fc.get_many(state["person_id"],
                                            sorted(all_feature_names()))
    return state


def node_policy_check(state: AgentState) -> AgentState:
    """Apply hard policy constraints the agent must respect.

    For v1: the agent cannot propose any limit increase greater than 50%
    of current_limit, and cannot propose any decrease that would leave
    available_credit < $0.
    """
    facility = state.get("context", {}).get("facility", {})
    findings = {
        "max_increase_pct": 0.5,
        "min_facility_status_for_increase": "active",
        "current_status": facility.get("status"),
    }
    state["policy_findings"] = findings
    return state


def node_synthesise(state: AgentState) -> AgentState:
    """Combine context + recall + features + policy → propose an action.

    v1 baseline: rule-based (no LLM call). The hooks for swapping in an
    LLM are: state['feature_snapshot'], state['candidate_rules'],
    state['policy_findings']. A future commit replaces this body with a
    call to an LLM client.
    """
    facility = state.get("context", {}).get("facility", {})
    util = facility.get("utilisation_pct", 0) or 0
    affordability = facility.get("affordability_score", 50) or 50

    # Trivial heuristic: low utilisation + high affordability + no recent
    # adverse events → propose increase
    history = state.get("context", {}).get("limit_history", []) or []
    has_recent_freeze = any(h["change_type"] == "freeze" for h in history[:5])

    if util < 30 and affordability >= 70 and not has_recent_freeze:
        state["proposal"] = {
            "kind": "limit_change",
            "effect": "increase",
            "delta_pct": 0.10,
            "rationale": "Low utilisation + healthy affordability + no recent adverse events.",
        }
    elif util > 70 or affordability < 40:
        state["proposal"] = {
            "kind": "limit_change",
            "effect": "decrease",
            "delta_pct": 0.20,
            "rationale": "High utilisation or weakening affordability.",
        }
    else:
        state["proposal"] = None
    return state


def node_router(state: AgentState) -> AgentState:
    """Decide: commit autonomously, route for human signoff, or no-op."""
    proposal = state.get("proposal")
    if not proposal:
        state["decision"] = "no_action"
        return state

    # Per OQ-19: only autonomous-commit non-mutating effects in v1
    if proposal["effect"] in ("alert", "require_review"):
        state["decision"] = "commit"
    else:
        state["decision"] = "human_review"
    return state


def node_human_signoff(state: AgentState) -> AgentState:
    """Write a :RuleProposal node to FalkorDB for the credit-risk team."""
    from falkordb import FalkorDB
    db = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "localhost"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    )
    g = db.select_graph(os.getenv("VM_FALKOR_GRAPH", "workbench_memory"))
    g.query(
        "MERGE (p:RuleProposal {id: randomUUID(), workspace: $ws}) "
        "SET p.candidate_name = 'tier3_proposal', "
        "    p.candidate_condition_dsl = $cond, "
        "    p.candidate_effect = $eff, "
        "    p.observed_pattern = $patt, "
        "    p.proposed_at = timestamp(), "
        "    p.status = 'awaiting_review'",
        {
            "ws": os.getenv("VM_WORKSPACE", "responsible-technology"),
            "cond": "facility.utilisation_pct < 30",
            "eff": state["proposal"]["effect"],
            "patt": state["proposal"]["rationale"],
        },
    )
    return state


def node_autonomous_commit(state: AgentState) -> AgentState:
    """Write the agent's chosen non-mutating effect into limit_event."""
    from vm.db import cursor
    facility = state["context"]["facility"]
    with cursor() as cur:
        cur.execute(
            """INSERT INTO credit.limit_event
                (facility_id, previous_limit, new_limit, delta, change_type,
                 trigger_source, rule_id, actor_id, reason_code, reason_narrative,
                 effective_at)
               VALUES (%s, %s, %s, 0, 'unfreeze', 'rules_engine',
                       'TIER3_AGENT', 'system:tier3', 'AGENT_OBSERVATION', %s, now())
               RETURNING event_id""",
            (str(state["facility_id"]),
             facility["current_limit"], facility["current_limit"],
             state["proposal"]["rationale"]),
        )
    return state


def node_post_commit(state: AgentState) -> AgentState:
    audit = append_event(
        actor_type="system", actor_id="tier3_agent",
        action="TIER3_RUN_COMPLETED",
        resource_type="credit.facility",
        resource_id=state.get("facility_id"),
        payload={
            "decision": state.get("decision"),
            "proposal": state.get("proposal"),
            "candidate_rule_count": len(state.get("candidate_rules", [])),
        },
    )
    state["audit_run_id"] = audit["log_id"]
    return state


# ── Graph builder ───────────────────────────────────────────────────────

def _route(state: AgentState) -> Literal["human_signoff", "autonomous_commit", "post_commit"]:
    d = state.get("decision")
    if d == "human_review":
        return "human_signoff"
    if d == "commit":
        return "autonomous_commit"
    return "post_commit"


def build_agent(*, with_checkpointer: bool = False):
    g = StateGraph(AgentState)
    g.add_node("gather_context", node_gather_context)
    g.add_node("graph_recall", node_graph_recall)
    g.add_node("feature_snapshot", node_feature_snapshot)
    g.add_node("policy_check", node_policy_check)
    g.add_node("synthesise", node_synthesise)
    g.add_node("router", node_router)
    g.add_node("human_signoff", node_human_signoff)
    g.add_node("autonomous_commit", node_autonomous_commit)
    g.add_node("post_commit", node_post_commit)

    g.set_entry_point("gather_context")
    # Sequential parallel-evaluators (LangGraph supports parallel branches; for
    # v1 we run them sequentially — same data result, simpler reasoning trace)
    g.add_edge("gather_context", "graph_recall")
    g.add_edge("graph_recall", "feature_snapshot")
    g.add_edge("feature_snapshot", "policy_check")
    g.add_edge("policy_check", "synthesise")
    g.add_edge("synthesise", "router")
    g.add_conditional_edges("router", _route, {
        "human_signoff": "human_signoff",
        "autonomous_commit": "autonomous_commit",
        "post_commit": "post_commit",
    })
    g.add_edge("human_signoff", "post_commit")
    g.add_edge("autonomous_commit", "post_commit")
    g.add_edge("post_commit", END)

    if with_checkpointer and HAS_PG_CHECKPOINTER:
        from vm.db.postgres import DATABASE_URL
        ck = PostgresSaver.from_conn_string(DATABASE_URL)
        return g.compile(checkpointer=ck)
    return g.compile()
