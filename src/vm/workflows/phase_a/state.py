"""Shared state for the Phase A (one-time setup) LangGraph.

Phase A operationalises US Patent 12,573,261 B2 §A — the prerequisites
that must be true before any drawdown can happen.

Three triggers fan into one graph + shared state shape; the trigger
determines which subpath runs (A1+A2 / A3 / A4). State is intentionally
TypedDict(total=False) so partial state slices serialise cleanly through
the LangGraph PostgresSaver checkpointer.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict


# ─── Public trigger labels ────────────────────────────────────────────────
# Three distinct entry causes; the router fans on `state["trigger"]`.

Trigger = Literal["kyc_completed", "operator_signup", "binding_request"]


# ─── Per-node status discipline (Travis's "never simulate" rule) ─────────
# Every node MUST write one of these to step_statuses[node_name]. There is
# no third state: either a real-system write happened or the node fails
# closed and we get an auditable not_implemented row.

NodeStatus = Literal["completed", "not_implemented", "failed", "skipped"]


class PhaseAState(TypedDict, total=False):
    """Workflow state shared across all 24 Phase A nodes.

    Fields are populated by whichever subpath runs; unrelated fields stay
    absent (TypedDict total=False) and serialise as None. The checkpointer
    persists this shape per node transition — that's how the patent's
    auditability claim becomes a SQL query rather than a narrative.
    """

    # ── Entry ────────────────────────────────────────────────────────────
    trigger: Trigger
    payload: dict[str, Any]
    workflow_run_id: str           # correlates checkpointer rows to a run
    actor_id: str | None           # i2c webhook id / ops user id / operator api key id
    actor_type: str | None         # "i2c_webhook" / "ops_admin" / "operator_api"

    # ── A1 outputs (person mint + per-person DB) ────────────────────────
    person_id: str | None
    person_dbname: str | None      # vm_person_<hex32>
    person_was_existing: bool      # dedupe hit vs new mint
    kyc_tier: str | None
    national_id_hash: str | None

    # ── A2 outputs (i2c credential issuance) ────────────────────────────
    credential_request_id: str | None
    credential_status: Literal["pending", "provisioned", "failed", "not_implemented"] | None
    credential_token: str | None    # hash only — raw token never lands in state

    # ── A3 outputs (operator onboarding) ────────────────────────────────
    operator_id: str | None
    operator_jurisdictions: list[str]
    operator_review_decision: Literal[
        "approved", "rejected", "pending", "not_implemented"
    ] | None
    operator_was_existing: bool

    # ── A4 outputs (binding mint) ───────────────────────────────────────
    binding_id: str | None
    binding_was_existing: bool

    # ── Audit + step discipline ─────────────────────────────────────────
    audit_event_ids: list[str]              # sequence_no's, one per emit_audit_* node
    step_statuses: dict[str, NodeStatus]    # node_name → status
    error: dict[str, Any] | None            # {step, kind, detail} on any failure
