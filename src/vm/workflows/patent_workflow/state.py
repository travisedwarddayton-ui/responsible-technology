"""PatentWorkflowState — composite state spanning all four phases.

The canonical patent §A→B→C→D walkthrough is a single conceptual
workflow even though production splits it across HTTP requests. This
state shape carries every output a downstream phase needs from its
upstream(s).

Designed for synthetic end-to-end demos and audit replays — production
invocations still go through the individual phase graphs separately,
but the meta-graph proves the patent's claim composes.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

PhaseStatus = Literal["completed", "rejected", "skipped", "not_implemented", "failed"]


class PatentWorkflowState(TypedDict, total=False):
    # ── Run identity ─────────────────────────────────────────────────────
    workflow_run_id: str
    started_at: str

    # ── Phase A inputs (one per trigger; supply just the one you exercise) ──
    kyc_payload: dict[str, Any] | None
    operator_signup_payload: dict[str, Any] | None
    binding_request_payload: dict[str, Any] | None

    # ── Phase A outputs (the things downstream phases need) ─────────────
    person_id: str | None
    operator_id: str | None
    binding_id: str | None
    person_dbname: str | None

    # ── Phase B prelude inputs (built from Phase A outputs or supplied) ─
    auth_request_id: str | None
    body_bytes: bytes | None
    timestamp_header: str | None
    signature_header: str | None
    auth_payload: dict[str, Any] | None

    # ── Phase B prelude outputs ──────────────────────────────────────────
    signature_verified: bool
    is_replay: bool
    normalised_payload: dict[str, Any] | None
    person_dsn: str | None

    # ── Phase B (Governor) inputs ────────────────────────────────────────
    governor_input: dict[str, Any] | None     # built from prelude outputs

    # ── Phase B (Governor) outputs ───────────────────────────────────────
    decision: str | None
    reason_code: str | None
    limit_event_id: str | None
    audit_sequence_no: int | None
    compiled_artifact_id: str | None

    # ── Phase C / D placeholders (real wiring in step 3) ────────────────
    transaction_posted: bool
    drawdown_id: str | None
    broadcast_attempts: list[dict[str, Any]]

    # ── Per-phase status + audit chain ───────────────────────────────────
    phase_statuses: dict[str, PhaseStatus]    # {"phase_a": "completed", ...}
    audit_event_ids: list[str]
    error: dict[str, Any] | None
