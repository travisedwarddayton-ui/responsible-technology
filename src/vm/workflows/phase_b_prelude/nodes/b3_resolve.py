"""B3 — Jurisdiction + binding resolve.

Wraps `vm.service.i2c.resolver.resolve_binding(card_token, i2c_merchant_id)`.
Distinct failure modes (card missing / card revoked / person forgotten /
operator missing / no active binding) each get their own audit row with
the ResolutionFailure value so the Phase B QA can verify per-mode
coverage at refinement time.
"""

from __future__ import annotations

import logging

from vm.workflows.phase_b_prelude.nodes.audit import emit_audit
from vm.workflows.phase_b_prelude.state import PhaseBPreludeState

log = logging.getLogger("vm.workflows.phase_b_prelude.b3")


def b3_resolve_binding(state: PhaseBPreludeState) -> PhaseBPreludeState:
    if state.get("error") or state.get("is_replay"):
        return {}

    np = state.get("normalised_payload") or {}
    card_token       = np.get("card_token")
    i2c_merchant_id  = np.get("i2c_merchant_id")
    if not card_token or not i2c_merchant_id:
        return {
            "resolution_failure": "missing_inputs",
            "error": {"step": "b3_resolve_binding", "kind": "missing_inputs", "detail": ""},
            **emit_audit(
                state,
                node_name="b3_resolve_binding",
                action="B3_RESOLVE_FAIL",
                resource_type="platform.binding",
                resource_id=None,
                status="failed",
                payload={"reason": "missing_inputs"},
            ),
        }

    try:
        from vm.service.i2c.resolver import resolve_binding  # type: ignore
        result = resolve_binding(card_token=card_token, i2c_merchant_id=i2c_merchant_id)
    except Exception as e:
        log.exception("b3_resolve_binding error")
        return {
            "resolution_failure": "exception",
            "error": {"step": "b3_resolve_binding", "kind": "exception", "detail": str(e)},
            **emit_audit(
                state,
                node_name="b3_resolve_binding",
                action="B3_RESOLVE_ERROR",
                resource_type="platform.binding",
                resource_id=None,
                status="failed",
                payload={"error": str(e)},
            ),
        }

    # ResolutionResult has either `.ok=True` with ids, or `.failure` enum
    if getattr(result, "failure", None) is not None:
        fkind = result.failure.value if hasattr(result.failure, "value") else str(result.failure)
        return {
            "resolution_failure": fkind,
            "error": {"step": "b3_resolve_binding", "kind": "resolution_failure",
                      "detail": fkind},
            **emit_audit(
                state,
                node_name="b3_resolve_binding",
                action="B3_RESOLVE_REJECT",
                resource_type="platform.binding",
                resource_id=None,
                status="rejected",
                payload={"failure": fkind},
            ),
        }

    return {
        "person_id":   str(getattr(result, "person_id", "") or "") or None,
        "operator_id": str(getattr(result, "operator_id", "") or "") or None,
        "binding_id":  str(getattr(result, "binding_id", "") or "") or None,
        "resolution_failure": None,
        **emit_audit(
            state,
            node_name="b3_resolve_binding",
            action="B3_RESOLVE_OK",
            resource_type="platform.binding",
            resource_id=str(getattr(result, "binding_id", "")) or None,
            status="completed",
            payload={
                "person_id":   str(getattr(result, "person_id", "")),
                "operator_id": str(getattr(result, "operator_id", "")),
            },
        ),
    }
