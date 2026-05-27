"""Phase A3 — Operator onboarding.

Mints a row in `platform.operator` after compliance/license review.
The seed path in `scripts/seed_demo.py:_ensure_operator` only handles
the demo operator; production review (jurisdiction-by-jurisdiction
license check, compliance approval queue) is `not_implemented` and
fails closed.
"""

from __future__ import annotations

import logging
from uuid import uuid4

from vm.db import cursor
from vm.workflows.phase_a.nodes.audit import emit_audit
from vm.workflows.phase_a.state import PhaseAState

log = logging.getLogger("vm.workflows.phase_a.a3")


REQUIRED_OPERATOR_FIELDS = (
    "operator_name",
    "operator_type",          # 'sportsbook' | 'casino' | 'lottery' | 'fantasy'
    "jurisdiction_code",
    "operator_jurisdictions", # list of US-XX codes the operator is licensed in
)


def a3_validate_payload(state: PhaseAState) -> PhaseAState:
    payload = state.get("payload") or {}
    missing = [f for f in REQUIRED_OPERATOR_FIELDS if not payload.get(f)]
    if missing:
        return {
            "error": {"step": "a3_validate_payload", "kind": "missing_fields", "detail": missing},
            **emit_audit(
                state,
                node_name="a3_validate_payload",
                action="A3_VALIDATE_REJECT",
                resource_type="ops.operator_signup",
                resource_id=None,
                status="failed",
                payload={"missing_fields": missing},
            ),
        }

    return {
        "operator_jurisdictions": payload["operator_jurisdictions"],
        **emit_audit(
            state,
            node_name="a3_validate_payload",
            action="A3_VALIDATE_OK",
            resource_type="ops.operator_signup",
            resource_id=None,
            status="completed",
        ),
    }


def a3_license_check(state: PhaseAState) -> PhaseAState:
    """Per-jurisdiction license verification. Production needs a
    licensure registry per state; not wired."""
    if state.get("error"):
        return {}

    return {
        "operator_review_decision": "not_implemented",
        **emit_audit(
            state,
            node_name="a3_license_check",
            action="A3_LICENSE_CHECK_NOT_IMPLEMENTED",
            resource_type="ops.license_registry",
            resource_id=None,
            status="not_implemented",
            payload={
                "reason": "per-state licensure registry not yet integrated",
                "jurisdictions": state.get("operator_jurisdictions") or [],
            },
        ),
    }


def a3_compliance_review(state: PhaseAState) -> PhaseAState:
    """Manual compliance approval gate. Production needs a human-review
    queue; not wired."""
    if state.get("error"):
        return {}

    return emit_audit(
        state,
        node_name="a3_compliance_review",
        action="A3_COMPLIANCE_REVIEW_NOT_IMPLEMENTED",
        resource_type="ops.compliance_queue",
        resource_id=None,
        status="not_implemented",
        payload={"reason": "human-review queue not yet integrated"},
    )


def a3_mint_operator(state: PhaseAState) -> PhaseAState:
    """Insert platform.operator. The mint itself IS implemented — the
    seed script does it — so we materialise the row in 'onboarding'
    status. Promotion to 'active' requires compliance review (above) to
    complete, which currently doesn't happen, so operators minted by
    this path will not actually be eligible to bind. This is the right
    fail-closed behaviour."""
    if state.get("error"):
        return {}

    payload = state.get("payload") or {}
    new_oid = str(uuid4())

    try:
        with cursor() as cur:
            cur.execute(
                """
                INSERT INTO platform.operator (
                  operator_id, operator_name, operator_type,
                  jurisdiction_code, status
                ) VALUES (
                  %s, %s, %s::platform.operator_type_t, %s,
                  'onboarding'::platform.operator_status_t
                )
                ON CONFLICT DO NOTHING
                RETURNING operator_id::text AS oid
                """,
                (
                    new_oid,
                    payload["operator_name"],
                    payload["operator_type"],
                    payload["jurisdiction_code"],
                ),
            )
            row = cur.fetchone()
            oid = (row.get("oid") if row else new_oid)
    except Exception as e:
        log.exception("a3_mint_operator db error")
        return {
            "error": {"step": "a3_mint_operator", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a3_mint_operator",
                action="A3_MINT_FAIL",
                resource_type="platform.operator",
                resource_id=None,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    return {
        "operator_id": oid,
        "operator_was_existing": False,
        **emit_audit(
            state,
            node_name="a3_mint_operator",
            action="A3_MINT_OK",
            resource_type="platform.operator",
            resource_id=oid,
            status="completed",
            payload={"status": "onboarding"},
        ),
    }


def a3_emit_audit(state: PhaseAState) -> PhaseAState:
    """Terminal audit row for A3."""
    return emit_audit(
        state,
        node_name="a3_emit_audit",
        action="A3_PHASE_DONE",
        resource_type="platform.operator",
        resource_id=state.get("operator_id"),
        status="completed",
    )
