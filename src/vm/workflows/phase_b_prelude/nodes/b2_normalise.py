"""B2 — Request normalisation.

Coerce the inbound payload into the canonical shape every downstream
node expects: required fields (auth_request_id, card_token,
i2c_merchant_id, amount), correct types, currency codes upper-cased,
amounts as Decimal-friendly strings.

The production handler does this via Pydantic on the FastAPI side; this
node mirrors the same validation so the prelude graph is self-contained
when invoked outside an HTTP request (e.g. from the meta-graph).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from vm.workflows.phase_b_prelude.nodes.audit import emit_audit
from vm.workflows.phase_b_prelude.state import PhaseBPreludeState


REQUIRED = ("auth_request_id", "card_token", "i2c_merchant_id", "amount", "currency", "mcc")


def b2_normalise_request(state: PhaseBPreludeState) -> PhaseBPreludeState:
    if state.get("error") or state.get("is_replay"):
        # Replay path doesn't need re-normalisation
        return {}

    payload = state.get("payload") or {}
    errors: list[str] = []

    missing = [f for f in REQUIRED if not payload.get(f)]
    if missing:
        errors.append(f"missing fields: {missing}")

    # Amount must be parseable as Decimal
    raw_amount = payload.get("amount")
    if raw_amount is not None:
        try:
            Decimal(str(raw_amount))
        except (InvalidOperation, ValueError):
            errors.append(f"amount not decimal-parseable: {raw_amount!r}")

    # Currency uppercase, 3 chars
    raw_currency = payload.get("currency")
    if raw_currency is not None:
        if not isinstance(raw_currency, str) or len(raw_currency) != 3:
            errors.append(f"currency must be 3-char string, got {raw_currency!r}")

    if errors:
        return {
            "normalisation_errors": errors,
            "normalised_payload": None,
            "error": {"step": "b2_normalise_request", "kind": "validation",
                      "detail": errors},
            **emit_audit(
                state,
                node_name="b2_normalise_request",
                action="B2_NORMALISE_REJECT",
                resource_type="i2c.webhook",
                resource_id=state.get("auth_request_id"),
                status="rejected",
                payload={"errors": errors},
            ),
        }

    normalised: dict[str, Any] = {
        "auth_request_id":  str(payload["auth_request_id"]),
        "card_token":        str(payload["card_token"]),
        "i2c_merchant_id":   str(payload["i2c_merchant_id"]),
        "amount":            str(Decimal(str(payload["amount"]))),
        "currency":          str(payload["currency"]).upper(),
        "mcc":               str(payload["mcc"]),
    }

    return {
        "normalised_payload": normalised,
        "normalisation_errors": [],
        **emit_audit(
            state,
            node_name="b2_normalise_request",
            action="B2_NORMALISE_OK",
            resource_type="i2c.webhook",
            resource_id=state.get("auth_request_id"),
            status="completed",
        ),
    }
