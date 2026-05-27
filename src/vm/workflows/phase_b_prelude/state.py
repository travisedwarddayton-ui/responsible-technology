"""Phase B prelude state — what the 5 nodes pass forward to the Governor.

The prelude wraps the existing i2c webhook handler's inline B0-B4 logic
as audit-emitting graph nodes. State carries the raw inbound payload,
the verification verdicts, and the resolved (person_id, operator_id,
binding_id) tuple that the Governor needs as input.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

NodeStatus = Literal["completed", "rejected", "failed"]


class PhaseBPreludeState(TypedDict, total=False):
    # ── Entry ────────────────────────────────────────────────────────────
    auth_request_id: str
    body_bytes: bytes                  # raw request body (for HMAC)
    timestamp_header: str | None
    signature_header: str | None
    payload: dict[str, Any]            # parsed JSON body
    workflow_run_id: str

    # ── B0 outputs ───────────────────────────────────────────────────────
    signature_verified: bool
    signature_failure: str | None      # SignatureFailure.value when rejected

    # ── B1 outputs ───────────────────────────────────────────────────────
    is_replay: bool                    # idempotency hit — same auth_request_id seen
    prior_decision_id: str | None      # event_id from replayed audit row

    # ── B2 outputs ───────────────────────────────────────────────────────
    normalised_payload: dict[str, Any] | None
    normalisation_errors: list[str]

    # ── B3 outputs ───────────────────────────────────────────────────────
    person_id: str | None
    operator_id: str | None
    binding_id: str | None
    resolution_failure: str | None     # ResolutionFailure.value when binding missing

    # ── B4 outputs ───────────────────────────────────────────────────────
    person_dbname: str | None
    person_dsn: str | None

    # ── Audit + step discipline ──────────────────────────────────────────
    audit_event_ids: list[str]
    step_statuses: dict[str, NodeStatus]
    error: dict[str, Any] | None        # {step, kind, detail}
