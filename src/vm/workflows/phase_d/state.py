"""Phase D state — cross-operator broadcast workflow.

One graph handles all four patent §D events via conditional fan-out on
`event_type`. The resolved binding set, signed payloads, and per-attempt
audit IDs all live in this shared state shape.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

EventType = Literal[
    "limit_changed",        # D1 — facility.current_limit mutated
    "self_excluded",        # D2 — person.self_excluded_until set
    "binding_revoked",      # D3 — binding.status → revoked
    "denylist_changed",     # D4 — deny-list entry added/removed
]

NodeStatus = Literal["completed", "rejected", "skipped", "not_implemented", "failed"]


class PhaseDState(TypedDict, total=False):
    # ── Entry ────────────────────────────────────────────────────────────
    workflow_run_id: str
    event_type: EventType
    event_payload: dict[str, Any]

    # ── Resolved set of bindings to notify ──────────────────────────────
    person_id: str | None         # for D1/D2 (per-person events)
    binding_id: str | None        # for D3 (per-binding event)
    affected_bindings: list[dict[str, Any]]   # [{binding_id, operator_id, api_endpoint, secret_id}]

    # ── Per-attempt records ──────────────────────────────────────────────
    webhook_attempts: list[dict[str, Any]]
    webhook_succeeded: int
    webhook_failed: int
    webhook_skipped: int          # stub mode (VM_PHASE_D_LIVE!=1) or missing endpoint

    # ── Audit + step discipline ──────────────────────────────────────────
    audit_event_ids: list[str]
    step_statuses: dict[str, NodeStatus]
    error: dict[str, Any] | None
