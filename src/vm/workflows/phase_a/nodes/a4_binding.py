"""Phase A4 — Binding creation.

Links an existing person to an existing operator with an
`operator_player_id` (the operator's local handle). One node per
precondition + one for the mint + one terminal audit row.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from uuid import uuid4

from vm.db import cursor
from vm.workflows.phase_a.nodes.audit import emit_audit
from vm.workflows.phase_a.state import PhaseAState

log = logging.getLogger("vm.workflows.phase_a.a4")


REQUIRED_BINDING_FIELDS = (
    "person_id",
    "operator_id",
    "operator_player_id",
    "scopes",                 # list, may be empty
    "jurisdiction_code",
)


def a4_validate_payload(state: PhaseAState) -> PhaseAState:
    payload = state.get("payload") or {}
    missing = [f for f in REQUIRED_BINDING_FIELDS if f not in payload]
    if missing:
        return {
            "error": {"step": "a4_validate_payload", "kind": "missing_fields", "detail": missing},
            **emit_audit(
                state,
                node_name="a4_validate_payload",
                action="A4_VALIDATE_REJECT",
                resource_type="ops.binding_request",
                resource_id=None,
                status="failed",
                payload={"missing_fields": missing},
            ),
        }

    return emit_audit(
        state,
        node_name="a4_validate_payload",
        action="A4_VALIDATE_OK",
        resource_type="ops.binding_request",
        resource_id=None,
        status="completed",
    )


def a4_resolve_person(state: PhaseAState) -> PhaseAState:
    if state.get("error"):
        return {}

    pid = state["payload"]["person_id"]
    try:
        with cursor() as cur:
            cur.execute(
                "SELECT person_id::text AS pid, kyc_status FROM identity.person WHERE person_id = %s",
                (pid,),
            )
            row = cur.fetchone()
    except Exception as e:
        return {
            "error": {"step": "a4_resolve_person", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a4_resolve_person",
                action="A4_RESOLVE_PERSON_FAIL",
                resource_type="identity.person",
                resource_id=pid,
                status="failed",
            ),
        }

    if not row:
        return {
            "error": {"step": "a4_resolve_person", "kind": "person_not_found", "detail": pid},
            **emit_audit(
                state,
                node_name="a4_resolve_person",
                action="A4_PERSON_NOT_FOUND",
                resource_type="identity.person",
                resource_id=pid,
                status="failed",
            ),
        }

    return {
        "person_id": row["pid"],
        **emit_audit(
            state,
            node_name="a4_resolve_person",
            action="A4_RESOLVE_PERSON_OK",
            resource_type="identity.person",
            resource_id=row["pid"],
            status="completed",
            payload={"kyc_status": row.get("kyc_status")},
        ),
    }


def a4_resolve_operator(state: PhaseAState) -> PhaseAState:
    if state.get("error"):
        return {}

    oid = state["payload"]["operator_id"]
    try:
        with cursor() as cur:
            cur.execute(
                "SELECT operator_id::text AS oid, status, jurisdiction_code "
                "FROM platform.operator WHERE operator_id = %s",
                (oid,),
            )
            row = cur.fetchone()
    except Exception as e:
        return {
            "error": {"step": "a4_resolve_operator", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a4_resolve_operator",
                action="A4_RESOLVE_OPERATOR_FAIL",
                resource_type="platform.operator",
                resource_id=oid,
                status="failed",
            ),
        }

    if not row:
        return {
            "error": {"step": "a4_resolve_operator", "kind": "operator_not_found", "detail": oid},
            **emit_audit(
                state,
                node_name="a4_resolve_operator",
                action="A4_OPERATOR_NOT_FOUND",
                resource_type="platform.operator",
                resource_id=oid,
                status="failed",
            ),
        }

    if row.get("status") != "active":
        return {
            "error": {
                "step": "a4_resolve_operator",
                "kind": "operator_not_active",
                "detail": f"operator status={row.get('status')}; binding requires active",
            },
            **emit_audit(
                state,
                node_name="a4_resolve_operator",
                action="A4_OPERATOR_NOT_ACTIVE",
                resource_type="platform.operator",
                resource_id=oid,
                status="failed",
                payload={"status": row.get("status")},
            ),
        }

    return {
        "operator_id": row["oid"],
        **emit_audit(
            state,
            node_name="a4_resolve_operator",
            action="A4_RESOLVE_OPERATOR_OK",
            resource_type="platform.operator",
            resource_id=row["oid"],
            status="completed",
        ),
    }


def a4_validate_jurisdiction(state: PhaseAState) -> PhaseAState:
    """Person's jurisdiction must match the operator's license set.
    Cross-jurisdiction binding is the most common A4 reject reason."""
    if state.get("error"):
        return {}

    requested = state["payload"]["jurisdiction_code"]
    # Production: check operator.licensed_jurisdictions list. The schema
    # carries only operator.jurisdiction_code today; this is a partial
    # implementation and the QA graph will surface it.
    try:
        with cursor() as cur:
            cur.execute(
                "SELECT jurisdiction_code FROM platform.operator WHERE operator_id = %s",
                (state["operator_id"],),
            )
            row = cur.fetchone()
    except Exception as e:
        return {
            "error": {"step": "a4_validate_jurisdiction", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a4_validate_jurisdiction",
                action="A4_JURISDICTION_CHECK_FAIL",
                resource_type="platform.operator",
                resource_id=state["operator_id"],
                status="failed",
            ),
        }

    op_juris = (row or {}).get("jurisdiction_code")
    if op_juris != requested:
        return {
            "error": {
                "step": "a4_validate_jurisdiction",
                "kind": "jurisdiction_mismatch",
                "detail": f"requested={requested} operator_licensed_in={op_juris}",
            },
            **emit_audit(
                state,
                node_name="a4_validate_jurisdiction",
                action="A4_JURISDICTION_MISMATCH",
                resource_type="platform.binding",
                resource_id=None,
                status="failed",
                payload={"requested": requested, "operator_juris": op_juris},
            ),
        }

    return emit_audit(
        state,
        node_name="a4_validate_jurisdiction",
        action="A4_JURISDICTION_OK",
        resource_type="platform.binding",
        resource_id=None,
        status="completed",
        payload={"jurisdiction": requested},
    )


def a4_dedupe_binding(state: PhaseAState) -> PhaseAState:
    """Look for an existing binding on (operator_id, operator_player_id).
    UNIQUE index in the schema enforces this; a hit short-circuits the
    mint."""
    if state.get("error"):
        return {}

    payload = state["payload"]
    try:
        with cursor() as cur:
            cur.execute(
                """
                SELECT binding_id::text AS bid FROM platform.binding
                WHERE operator_id = %s AND operator_player_id = %s
                """,
                (state["operator_id"], payload["operator_player_id"]),
            )
            row = cur.fetchone()
    except Exception as e:
        return {
            "error": {"step": "a4_dedupe_binding", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a4_dedupe_binding",
                action="A4_DEDUPE_FAIL",
                resource_type="platform.binding",
                resource_id=None,
                status="failed",
            ),
        }

    existing = row.get("bid") if row else None
    return {
        "binding_id": existing,
        "binding_was_existing": bool(existing),
        **emit_audit(
            state,
            node_name="a4_dedupe_binding",
            action="A4_DEDUPE_OK",
            resource_type="platform.binding",
            resource_id=existing,
            status="completed",
            payload={"existing": bool(existing)},
        ),
    }


def a4_mint_binding(state: PhaseAState) -> PhaseAState:
    if state.get("error"):
        return {}

    if state.get("binding_was_existing"):
        return emit_audit(
            state,
            node_name="a4_mint_binding",
            action="A4_MINT_SKIP_EXISTING",
            resource_type="platform.binding",
            resource_id=state["binding_id"],
            status="skipped",
        )

    payload = state["payload"]
    new_bid = str(uuid4())
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    try:
        with cursor() as cur:
            cur.execute(
                """
                INSERT INTO platform.binding (
                  binding_id, person_id, operator_id, operator_player_id,
                  binding_token_hash, scopes, status
                ) VALUES (
                  %s, %s, %s, %s, %s, %s,
                  'active'::platform.binding_status_t
                )
                ON CONFLICT (operator_id, operator_player_id) DO NOTHING
                RETURNING binding_id::text AS bid
                """,
                (
                    new_bid, state["person_id"], state["operator_id"],
                    payload["operator_player_id"], token_hash,
                    payload.get("scopes") or [],
                ),
            )
            row = cur.fetchone()
            bid = (row.get("bid") if row else new_bid)
    except Exception as e:
        return {
            "error": {"step": "a4_mint_binding", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a4_mint_binding",
                action="A4_MINT_FAIL",
                resource_type="platform.binding",
                resource_id=None,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    return {
        "binding_id": bid,
        **emit_audit(
            state,
            node_name="a4_mint_binding",
            action="A4_MINT_OK",
            resource_type="platform.binding",
            resource_id=bid,
            status="completed",
        ),
    }


def a4_emit_audit(state: PhaseAState) -> PhaseAState:
    return emit_audit(
        state,
        node_name="a4_emit_audit",
        action="A4_PHASE_DONE",
        resource_type="platform.binding",
        resource_id=state.get("binding_id"),
        status="completed",
    )
