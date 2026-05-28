"""Phase A LangGraph — three-trigger workflow operationalising patent §A.

Topology (single graph, conditional fan-out on `trigger`):

    START
      ↓
    trigger_router  ──[kyc_completed]──▶  a1_validate_payload
      │                                     ↓
      │                                   a1_dedupe_person
      │                                     ↓
      │                                   a1_mint_person
      │                                     ↓
      │                                   a1_provision_db
      │                                     ↓
      │                                   a1_register_router
      │                                     ↓
      │                                   a1_attach_basis
      │                                     ↓
      │                                   a2_request_card
      │                                     ↓
      │                                   a2_await_provisioned
      │                                     ↓
      │                                   a2_link_credential ──▶ END
      │
      ├──[operator_signup]──▶  a3_validate_payload ─▶ a3_license_check
      │                                                  ↓
      │                                              a3_compliance_review
      │                                                  ↓
      │                                              a3_mint_operator
      │                                                  ↓
      │                                              a3_emit_audit ──▶ END
      │
      └──[binding_request]──▶  a4_validate_payload ─▶ a4_resolve_person
                                                          ↓
                                                      a4_resolve_operator
                                                          ↓
                                                      a4_validate_jurisdiction
                                                          ↓
                                                      a4_dedupe_binding
                                                          ↓
                                                      a4_mint_binding
                                                          ↓
                                                      a4_emit_audit ──▶ END

24 nodes total. The "router" itself is implemented as a no-op entry
node + a conditional edge based on `state["trigger"]`.

Compile via `build_phase_a_graph()` for the standard (no-checkpointer)
shape, or `build_phase_a_graph(with_checkpointer=True)` to attach a
PostgresSaver against VM_DATABASE_URL.
"""

from __future__ import annotations

import logging
import os
from typing import Literal

from langgraph.graph import END, StateGraph

from vm.workflows.phase_a.nodes import a1_kyc, a2_credential, a3_operator, a4_binding
from vm.workflows.phase_a.nodes.router import route_on_trigger
from vm.workflows.phase_a.state import PhaseAState

log = logging.getLogger("vm.workflows.phase_a")

try:
    from langgraph.checkpoint.postgres import PostgresSaver  # type: ignore
    HAS_PG_CHECKPOINTER = True
except Exception:
    PostgresSaver = None  # type: ignore
    HAS_PG_CHECKPOINTER = False


DATABASE_URL = os.getenv(
    "VM_DATABASE_URL",
    "postgresql://vm:vm@localhost:5432/vm",
)


def _trigger_entry(state: PhaseAState) -> PhaseAState:
    """No-op entry node so the conditional edge has a real source.

    LangGraph requires conditional edges to originate from a named node;
    we can't fan straight from START. This node is the workflow's
    breadcrumb that the run actually started.
    """
    log.info("phase_a entry: trigger=%s run_id=%s",
             state.get("trigger"), state.get("workflow_run_id"))
    return {}


def build_phase_a_graph(*, with_checkpointer: bool = False):
    """Compile the Phase A StateGraph.

    `with_checkpointer=True` attaches a PostgresSaver — every state
    transition becomes a row in `langgraph_checkpoints`, giving the
    Tier-3 reasoning agent (and any auditor) a deterministic replay
    surface for §A.
    """
    g: StateGraph = StateGraph(PhaseAState)

    # Entry + router
    g.add_node("trigger_entry", _trigger_entry)
    g.set_entry_point("trigger_entry")

    # ── A1 subpath (KYC + per-person DB) ─────────────────────────────────
    g.add_node("a1_validate_payload", a1_kyc.a1_validate_payload)
    g.add_node("a1_dedupe_person",    a1_kyc.a1_dedupe_person)
    g.add_node("a1_mint_person",      a1_kyc.a1_mint_person)
    g.add_node("a1_provision_db",     a1_kyc.a1_provision_db)
    g.add_node("a1_register_router",  a1_kyc.a1_register_router)
    g.add_node("a1_attach_basis",     a1_kyc.a1_attach_basis)

    # ── A2 subpath (credential issuance — all fail-closed today) ─────────
    g.add_node("a2_request_card",       a2_credential.a2_request_card)
    g.add_node("a2_await_provisioned",  a2_credential.a2_await_provisioned)
    g.add_node("a2_link_credential",    a2_credential.a2_link_credential)

    # ── A3 subpath (operator onboarding) ─────────────────────────────────
    g.add_node("a3_validate_payload",   a3_operator.a3_validate_payload)
    g.add_node("a3_license_check",      a3_operator.a3_license_check)
    g.add_node("a3_compliance_review",  a3_operator.a3_compliance_review)
    g.add_node("a3_mint_operator",      a3_operator.a3_mint_operator)
    g.add_node("a3_emit_audit",         a3_operator.a3_emit_audit)

    # ── A4 subpath (binding mint) ────────────────────────────────────────
    g.add_node("a4_validate_payload",     a4_binding.a4_validate_payload)
    g.add_node("a4_resolve_person",       a4_binding.a4_resolve_person)
    g.add_node("a4_resolve_operator",     a4_binding.a4_resolve_operator)
    g.add_node("a4_validate_jurisdiction", a4_binding.a4_validate_jurisdiction)
    g.add_node("a4_dedupe_binding",       a4_binding.a4_dedupe_binding)
    g.add_node("a4_mint_binding",         a4_binding.a4_mint_binding)
    g.add_node("a4_emit_audit",           a4_binding.a4_emit_audit)

    # ── Conditional fan-out on trigger ───────────────────────────────────
    g.add_conditional_edges(
        "trigger_entry",
        route_on_trigger,
        {
            "a1": "a1_validate_payload",
            "a3": "a3_validate_payload",
            "a4": "a4_validate_payload",
        },
    )

    # ── A1 linear chain ──────────────────────────────────────────────────
    g.add_edge("a1_validate_payload",  "a1_dedupe_person")
    g.add_edge("a1_dedupe_person",     "a1_mint_person")
    g.add_edge("a1_mint_person",       "a1_provision_db")
    g.add_edge("a1_provision_db",      "a1_register_router")
    g.add_edge("a1_register_router",   "a1_attach_basis")
    g.add_edge("a1_attach_basis",      "a2_request_card")
    g.add_edge("a2_request_card",      "a2_await_provisioned")
    g.add_edge("a2_await_provisioned", "a2_link_credential")
    g.add_edge("a2_link_credential",   END)

    # ── A3 linear chain ──────────────────────────────────────────────────
    g.add_edge("a3_validate_payload",  "a3_license_check")
    g.add_edge("a3_license_check",     "a3_compliance_review")
    g.add_edge("a3_compliance_review", "a3_mint_operator")
    g.add_edge("a3_mint_operator",     "a3_emit_audit")
    g.add_edge("a3_emit_audit",        END)

    # ── A4 linear chain ──────────────────────────────────────────────────
    g.add_edge("a4_validate_payload",      "a4_resolve_person")
    g.add_edge("a4_resolve_person",        "a4_resolve_operator")
    g.add_edge("a4_resolve_operator",      "a4_validate_jurisdiction")
    g.add_edge("a4_validate_jurisdiction", "a4_dedupe_binding")
    g.add_edge("a4_dedupe_binding",        "a4_mint_binding")
    g.add_edge("a4_mint_binding",          "a4_emit_audit")
    g.add_edge("a4_emit_audit",            END)

    if with_checkpointer and HAS_PG_CHECKPOINTER:
        ck = PostgresSaver.from_conn_string(DATABASE_URL)
        return g.compile(checkpointer=ck)

    return g.compile()


# ─── Singleton (compile-once-per-process, mirrors decide/explain) ─────────

_GRAPH = None


def get_phase_a_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_phase_a_graph()
    return _GRAPH
