"""Phase C state — close-the-loop ingest of a posted transaction."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

NodeStatus = Literal["completed", "rejected", "skipped", "not_implemented", "failed"]


class PhaseCState(TypedDict, total=False):
    # ── Entry ────────────────────────────────────────────────────────────
    workflow_run_id: str
    transaction_id: str
    auth_request_id: str
    posted_amount: str           # Decimal-friendly string
    binding_id: str | None       # may be supplied (meta-graph) or resolved (C1)

    body_bytes: bytes | None
    timestamp_header: str | None
    signature_header: str | None

    # ── C1 outputs ───────────────────────────────────────────────────────
    signature_verified: bool
    is_duplicate_post: bool      # idempotency hit on audit.transaction_posted
    prior_auth_row: dict[str, Any] | None
    facility_id: str | None

    # ── C2 outputs ───────────────────────────────────────────────────────
    drawdown_id: str | None
    new_outstanding: str | None  # Decimal-friendly string

    # ── C3 outputs ───────────────────────────────────────────────────────
    features_refreshed: list[str]

    # ── C4 (deferred) ────────────────────────────────────────────────────
    reunderwrite_decision: Literal["needed", "skipped", "not_implemented"] | None

    # ── Audit ────────────────────────────────────────────────────────────
    audit_event_ids: list[str]
    step_statuses: dict[str, NodeStatus]
    error: dict[str, Any] | None
