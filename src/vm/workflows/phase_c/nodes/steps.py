"""Phase C nodes — close-the-loop after an i2c transaction posts.

Five nodes mapping to the patent's §C1-C4:

    c1_verify_signature          → reuse vm.service.i2c.signing.verify
    c1_idempotency_check         → audit.transaction_posted UNIQUE PK lookup
    c1_lookup_auth               → find the prior Phase-B decision row
    c2_drawdown_commit           → INSERT credit.drawdown + UPDATE credit.facility
    c3_feature_refresh           → rolling-window cache touch (Dragonfly)
    c4_reunderwrite_optional     → re-invoke Governor if features moved (stub)
"""

from __future__ import annotations

import logging
from decimal import Decimal
from uuid import uuid4

from vm.db import cursor
from vm.workflows.phase_c.nodes.audit import emit_audit
from vm.workflows.phase_c.state import PhaseCState

log = logging.getLogger("vm.workflows.phase_c")


# ─── C1.1 — verify signature ─────────────────────────────────────────────


def c1_verify_signature(state: PhaseCState) -> PhaseCState:
    body = state.get("body_bytes")
    if body is None:
        # Synthetic invocations (meta-graph) may skip HMAC; mark NA but
        # not failed so the rest of Phase C still exercises.
        return {
            "signature_verified": True,
            **emit_audit(
                state,
                node_name="c1_verify_signature",
                action="C1_HMAC_SKIPPED",
                resource_type="i2c.transaction_posted",
                resource_id=state.get("transaction_id"),
                status="skipped",
                payload={"reason": "no body — synthetic invocation"},
            ),
        }

    try:
        from vm.service.i2c.signing import verify, SignatureError  # type: ignore
        verify(
            body=body,
            timestamp_header=state.get("timestamp_header"),
            signature_header=state.get("signature_header"),
        )
    except SignatureError as e:
        return {
            "signature_verified": False,
            "error": {"step": "c1_verify_signature", "kind": "signature_error",
                      "detail": e.kind.value},
            **emit_audit(
                state,
                node_name="c1_verify_signature",
                action="C1_HMAC_REJECT",
                resource_type="i2c.transaction_posted",
                resource_id=state.get("transaction_id"),
                status="rejected",
                payload={"signature_failure": e.kind.value},
            ),
        }
    except Exception as e:
        return {
            "signature_verified": False,
            "error": {"step": "c1_verify_signature", "kind": "exception", "detail": str(e)},
            **emit_audit(
                state,
                node_name="c1_verify_signature",
                action="C1_HMAC_ERROR",
                resource_type="i2c.transaction_posted",
                resource_id=state.get("transaction_id"),
                status="failed",
            ),
        }

    return {
        "signature_verified": True,
        **emit_audit(
            state,
            node_name="c1_verify_signature",
            action="C1_HMAC_OK",
            resource_type="i2c.transaction_posted",
            resource_id=state.get("transaction_id"),
            status="completed",
        ),
    }


# ─── C1.2 — idempotency check on audit.transaction_posted ────────────────


def c1_idempotency_check(state: PhaseCState) -> PhaseCState:
    if state.get("error"):
        return {}

    tx_id = state.get("transaction_id")
    if not tx_id:
        return {
            "is_duplicate_post": False,
            "error": {"step": "c1_idempotency_check", "kind": "missing_transaction_id",
                      "detail": ""},
            **emit_audit(
                state,
                node_name="c1_idempotency_check",
                action="C1_IDEMPOTENCY_FAIL",
                resource_type="audit.transaction_posted",
                resource_id=None,
                status="failed",
            ),
        }

    try:
        with cursor() as cur:
            cur.execute(
                "SELECT transaction_id::text AS tid FROM audit.transaction_posted "
                "WHERE transaction_id = %s LIMIT 1",
                (tx_id,),
            )
            row = cur.fetchone()
    except Exception as e:
        return {
            "is_duplicate_post": False,
            "error": {"step": "c1_idempotency_check", "kind": "db_error",
                      "detail": str(e)},
            **emit_audit(
                state,
                node_name="c1_idempotency_check",
                action="C1_IDEMPOTENCY_DB_ERROR",
                resource_type="audit.transaction_posted",
                resource_id=tx_id,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    is_dupe = bool(row)
    return {
        "is_duplicate_post": is_dupe,
        **emit_audit(
            state,
            node_name="c1_idempotency_check",
            action="C1_IDEMPOTENCY_DUPLICATE" if is_dupe else "C1_IDEMPOTENCY_OK",
            resource_type="audit.transaction_posted",
            resource_id=tx_id,
            status="completed",
            payload={"is_duplicate": is_dupe},
        ),
    }


# ─── C1.3 — lookup the prior auth that this posting closes ───────────────


def c1_lookup_auth(state: PhaseCState) -> PhaseCState:
    if state.get("error") or state.get("is_duplicate_post"):
        return {}

    arid = state.get("auth_request_id")
    if not arid:
        return {
            "error": {"step": "c1_lookup_auth", "kind": "missing_auth_request_id",
                      "detail": ""},
            **emit_audit(
                state,
                node_name="c1_lookup_auth",
                action="C1_LOOKUP_AUTH_FAIL",
                resource_type="audit.i2c_webhook",
                resource_id=None,
                status="failed",
            ),
        }

    try:
        with cursor() as cur:
            cur.execute(
                "SELECT event_id::text AS eid, decision, person_id::text AS pid, "
                "       binding_id::text AS bid, amount::text AS amt "
                "FROM audit.i2c_webhook WHERE auth_request_id = %s LIMIT 1",
                (arid,),
            )
            row = cur.fetchone()
    except Exception as e:
        return {
            "error": {"step": "c1_lookup_auth", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="c1_lookup_auth",
                action="C1_LOOKUP_AUTH_DB_ERROR",
                resource_type="audit.i2c_webhook",
                resource_id=arid,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    if not row:
        return {
            "error": {"step": "c1_lookup_auth", "kind": "auth_not_found",
                      "detail": arid},
            **emit_audit(
                state,
                node_name="c1_lookup_auth",
                action="C1_AUTH_NOT_FOUND",
                resource_type="audit.i2c_webhook",
                resource_id=arid,
                status="rejected",
                payload={"reason": "money posted against an auth we never recorded"},
            ),
        }

    if row.get("decision") == "DECLINE":
        return {
            "error": {"step": "c1_lookup_auth", "kind": "auth_was_declined",
                      "detail": f"auth {arid} was DECLINEd by us"},
            **emit_audit(
                state,
                node_name="c1_lookup_auth",
                action="C1_AUTH_WAS_DECLINED",
                resource_type="audit.i2c_webhook",
                resource_id=arid,
                status="rejected",
                payload={"reason": "money posted against our DECLINE — operator drift"},
            ),
        }

    return {
        "prior_auth_row": dict(row),
        "binding_id": state.get("binding_id") or row.get("bid"),
        **emit_audit(
            state,
            node_name="c1_lookup_auth",
            action="C1_LOOKUP_AUTH_OK",
            resource_type="audit.i2c_webhook",
            resource_id=arid,
            status="completed",
            payload={"decision": row.get("decision")},
        ),
    }


# ─── C2 — drawdown commit ────────────────────────────────────────────────


def c2_drawdown_commit(state: PhaseCState) -> PhaseCState:
    """INSERT into credit.drawdown + UPDATE credit.facility.outstanding_balance.

    Two writes inside one transaction so the facility's balance never
    diverges from the sum-of-drawdowns ledger. UUID4 PK on credit.drawdown
    makes the insert collision-free; the UPDATE is keyed on facility_id
    which is UUID-unique per person.
    """
    if state.get("error") or state.get("is_duplicate_post"):
        return {}

    prior = state.get("prior_auth_row") or {}
    person_id   = prior.get("pid")
    binding_id  = state.get("binding_id")
    amount_str  = state.get("posted_amount") or prior.get("amt")
    if not (person_id and amount_str):
        return {
            "error": {"step": "c2_drawdown_commit", "kind": "missing_inputs",
                      "detail": {"person_id": bool(person_id), "amount": bool(amount_str)}},
            **emit_audit(
                state,
                node_name="c2_drawdown_commit",
                action="C2_COMMIT_FAIL",
                resource_type="credit.drawdown",
                resource_id=None,
                status="failed",
                payload={"reason": "missing inputs from prior auth"},
            ),
        }

    try:
        amount = Decimal(amount_str)
    except Exception:
        return {
            "error": {"step": "c2_drawdown_commit", "kind": "bad_amount",
                      "detail": amount_str},
            **emit_audit(
                state,
                node_name="c2_drawdown_commit",
                action="C2_COMMIT_BAD_AMOUNT",
                resource_type="credit.drawdown",
                resource_id=None,
                status="failed",
            ),
        }

    drawdown_id = str(uuid4())

    try:
        with cursor() as cur:
            # Find the active facility for this person (one per person v1)
            cur.execute(
                "SELECT facility_id::text AS fid, outstanding_balance::text AS out "
                "FROM credit.facility WHERE person_id = %s "
                "AND status NOT IN ('closed') "
                "ORDER BY originated_at DESC LIMIT 1",
                (person_id,),
            )
            fac = cur.fetchone()
            if not fac:
                return {
                    "error": {"step": "c2_drawdown_commit", "kind": "no_facility",
                              "detail": person_id},
                    **emit_audit(
                        state,
                        node_name="c2_drawdown_commit",
                        action="C2_NO_ACTIVE_FACILITY",
                        resource_type="credit.facility",
                        resource_id=None,
                        status="rejected",
                    ),
                }
            facility_id = fac["fid"]
            cur_outstanding = Decimal(fac.get("out") or "0")

            # Two writes — one tx
            cur.execute(
                """
                INSERT INTO credit.drawdown
                  (drawdown_id, facility_id, amount, operator_id, drawn_at)
                VALUES (%s, %s, %s, NULL, now())
                ON CONFLICT (drawdown_id) DO NOTHING
                """,
                (drawdown_id, facility_id, str(amount)),
            )
            new_outstanding = cur_outstanding + amount
            cur.execute(
                "UPDATE credit.facility "
                "SET outstanding_balance = %s, updated_at = now() "
                "WHERE facility_id = %s",
                (str(new_outstanding), facility_id),
            )
    except Exception as e:
        log.exception("c2_drawdown_commit db error")
        return {
            "error": {"step": "c2_drawdown_commit", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="c2_drawdown_commit",
                action="C2_COMMIT_DB_ERROR",
                resource_type="credit.drawdown",
                resource_id=drawdown_id,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    return {
        "facility_id": facility_id,
        "drawdown_id": drawdown_id,
        "new_outstanding": str(new_outstanding),
        **emit_audit(
            state,
            node_name="c2_drawdown_commit",
            action="C2_COMMIT_OK",
            resource_type="credit.drawdown",
            resource_id=drawdown_id,
            status="completed",
            payload={"facility_id": facility_id, "amount": str(amount),
                     "new_outstanding": str(new_outstanding)},
        ),
    }


# ─── C3 — feature refresh (rolling windows) ──────────────────────────────


def c3_feature_refresh(state: PhaseCState) -> PhaseCState:
    """Touch rolling-window features in DragonflyDB so the next decision
    sees the new drawdown.

    v1: write a single hot-path feature `feature.cumulative_drawdown_30d`
    per facility. The real Phase C completion is the full projector that
    recomputes every rolling window — that's scoped for later.
    """
    if state.get("error") or state.get("is_duplicate_post"):
        return {}

    facility_id = state.get("facility_id")
    new_out = state.get("new_outstanding")
    if not (facility_id and new_out):
        return emit_audit(
            state,
            node_name="c3_feature_refresh",
            action="C3_REFRESH_SKIP",
            resource_type="dragonfly.feature",
            resource_id=facility_id,
            status="skipped",
            payload={"reason": "no facility/amount to refresh"},
        )

    try:
        import os
        import redis  # type: ignore
        url = os.getenv("VM_DRAGONFLY_URL", "redis://dragonfly:6379/0")
        r = redis.Redis.from_url(url, decode_responses=True)
        key = f"feature.outstanding_balance::{facility_id}"
        r.set(key, new_out, ex=86400)
        refreshed = [key]
    except Exception as e:
        return {
            "features_refreshed": [],
            **emit_audit(
                state,
                node_name="c3_feature_refresh",
                action="C3_REFRESH_ERROR",
                resource_type="dragonfly.feature",
                resource_id=facility_id,
                status="failed",
                payload={"error": str(e)},
            ),
        }

    return {
        "features_refreshed": refreshed,
        **emit_audit(
            state,
            node_name="c3_feature_refresh",
            action="C3_REFRESH_OK",
            resource_type="dragonfly.feature",
            resource_id=facility_id,
            status="completed",
            payload={"keys": refreshed},
        ),
    }


# ─── C4 — re-underwrite (stub) ───────────────────────────────────────────


def c4_reunderwrite_optional(state: PhaseCState) -> PhaseCState:
    """Decide whether the new feature snapshot warrants re-running the
    Governor. Real continuous-re-underwriting logic is scoped; this
    stub fails-closed as not_implemented so the patent claim's auditability
    is preserved."""
    return {
        "reunderwrite_decision": "not_implemented",
        **emit_audit(
            state,
            node_name="c4_reunderwrite_optional",
            action="C4_REUNDERWRITE_NOT_IMPLEMENTED",
            resource_type="credit.facility",
            resource_id=state.get("facility_id"),
            status="not_implemented",
            payload={"reason": "continuous re-underwriting deferred"},
        ),
    }
