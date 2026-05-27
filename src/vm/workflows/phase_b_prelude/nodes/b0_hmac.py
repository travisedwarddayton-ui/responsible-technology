"""B0 — HMAC signature verification.

Wraps `vm.service.i2c.signing.verify` as a graph node. The existing
production webhook handler calls the same primitive inline; we delegate
to it and audit the verdict so every rejection is replayable.
"""

from __future__ import annotations

import logging

from vm.workflows.phase_b_prelude.nodes.audit import emit_audit
from vm.workflows.phase_b_prelude.state import PhaseBPreludeState

log = logging.getLogger("vm.workflows.phase_b_prelude.b0")


def b0_verify_hmac(state: PhaseBPreludeState) -> PhaseBPreludeState:
    body = state.get("body_bytes")
    ts   = state.get("timestamp_header")
    sig  = state.get("signature_header")

    if body is None:
        return {
            "signature_verified": False,
            "signature_failure": "missing_body",
            "error": {"step": "b0_verify_hmac", "kind": "missing_body", "detail": ""},
            **emit_audit(
                state,
                node_name="b0_verify_hmac",
                action="B0_HMAC_REJECT",
                resource_type="i2c.webhook",
                resource_id=state.get("auth_request_id"),
                status="rejected",
                payload={"reason": "missing_body"},
            ),
        }

    try:
        from vm.service.i2c.signing import verify, SignatureError  # type: ignore
        verify(body=body, timestamp_header=ts, signature_header=sig)
    except SignatureError as e:
        return {
            "signature_verified": False,
            "signature_failure": e.kind.value,
            "error": {"step": "b0_verify_hmac", "kind": "signature_error",
                      "detail": e.kind.value},
            **emit_audit(
                state,
                node_name="b0_verify_hmac",
                action="B0_HMAC_REJECT",
                resource_type="i2c.webhook",
                resource_id=state.get("auth_request_id"),
                status="rejected",
                payload={"signature_failure": e.kind.value},
            ),
        }
    except Exception as e:
        log.exception("b0_verify_hmac unexpected error")
        return {
            "signature_verified": False,
            "signature_failure": "unexpected_error",
            "error": {"step": "b0_verify_hmac", "kind": "unexpected", "detail": str(e)},
            **emit_audit(
                state,
                node_name="b0_verify_hmac",
                action="B0_HMAC_ERROR",
                resource_type="i2c.webhook",
                resource_id=state.get("auth_request_id"),
                status="failed",
                payload={"error": str(e)},
            ),
        }

    return {
        "signature_verified": True,
        "signature_failure": None,
        **emit_audit(
            state,
            node_name="b0_verify_hmac",
            action="B0_HMAC_OK",
            resource_type="i2c.webhook",
            resource_id=state.get("auth_request_id"),
            status="completed",
        ),
    }
