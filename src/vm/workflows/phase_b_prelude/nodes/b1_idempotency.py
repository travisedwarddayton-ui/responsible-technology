"""B1 — Idempotency check.

Looks up `audit.i2c_webhook` by `auth_request_id`. If found, surface the
prior decision and short-circuit the rest of the graph — the handler
must replay the original response, not run the decision twice.

UNIQUE constraint on audit.i2c_webhook(auth_request_id) is the durable
guard; this node's read is the early-return optimisation.
"""

from __future__ import annotations

import logging

from vm.db import cursor
from vm.workflows.phase_b_prelude.nodes.audit import emit_audit
from vm.workflows.phase_b_prelude.state import PhaseBPreludeState

log = logging.getLogger("vm.workflows.phase_b_prelude.b1")


def b1_idempotency_check(state: PhaseBPreludeState) -> PhaseBPreludeState:
    if state.get("error"):
        return {}

    arid = state.get("auth_request_id")
    if not arid:
        return {
            "is_replay": False,
            "error": {"step": "b1_idempotency_check", "kind": "missing_auth_request_id",
                      "detail": ""},
            **emit_audit(
                state,
                node_name="b1_idempotency_check",
                action="B1_IDEMPOTENCY_FAIL",
                resource_type="audit.i2c_webhook",
                resource_id=None,
                status="failed",
                payload={"reason": "missing_auth_request_id"},
            ),
        }

    try:
        with cursor() as cur:
            cur.execute(
                "SELECT event_id::text AS eid FROM audit.i2c_webhook "
                "WHERE auth_request_id = %s LIMIT 1",
                (arid,),
            )
            row = cur.fetchone()
    except Exception as e:
        log.exception("b1_idempotency_check db error")
        return {
            "is_replay": False,
            "error": {"step": "b1_idempotency_check", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="b1_idempotency_check",
                action="B1_IDEMPOTENCY_DB_ERROR",
                resource_type="audit.i2c_webhook",
                resource_id=arid,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    is_replay = bool(row)
    prior_id = (row or {}).get("eid")

    return {
        "is_replay": is_replay,
        "prior_decision_id": prior_id,
        **emit_audit(
            state,
            node_name="b1_idempotency_check",
            action="B1_IDEMPOTENCY_REPLAY" if is_replay else "B1_IDEMPOTENCY_OK",
            resource_type="audit.i2c_webhook",
            resource_id=arid,
            status="completed",
            payload={"is_replay": is_replay, "prior_decision_id": prior_id},
        ),
    }
