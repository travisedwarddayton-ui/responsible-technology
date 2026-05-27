"""Four event-type nodes for Phase D outbound broadcasts.

    d1_limit_changed       — fan to all active bindings for the person
    d2_self_excluded       — fan to all active bindings for the person
    d3_binding_revoked     — fan to the one specific binding (operator notice)
    d4_denylist_changed    — fan to ALL active bindings (cache invalidation)

Plus three shared nodes:

    resolve_bindings       — runs first; populates state.affected_bindings
    fan_out_webhooks       — iterates bindings, signs, delivers, records
    summarise_broadcast    — final audit row with counts

The graph topology routes from `resolve_bindings` through the event-
specific resolver (d1/d2/d3/d4) into the common fan_out → summarise tail.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from vm.workflows.phase_d.nodes.audit import emit_audit
from vm.workflows.phase_d.nodes.common import (
    deliver_webhook,
    resolve_all_active_bindings,
    resolve_binding_by_id,
    resolve_bindings_for_person,
    sign_webhook_payload,
)
from vm.workflows.phase_d.state import PhaseDState

log = logging.getLogger("vm.workflows.phase_d.events")


# ─── Per-event resolver nodes ────────────────────────────────────────────


def d1_limit_changed(state: PhaseDState) -> PhaseDState:
    """Resolve which bindings to notify of a limit change."""
    pid = state.get("person_id")
    if not pid:
        return {
            "error": {"step": "d1_limit_changed", "kind": "missing_person_id",
                      "detail": ""},
            **emit_audit(
                state, node_name="d1_limit_changed",
                action="D1_RESOLVE_FAIL", resource_type="platform.binding",
                resource_id=None, status="failed",
                payload={"reason": "missing person_id"},
            ),
        }
    bindings = resolve_bindings_for_person(pid)
    return {
        "affected_bindings": bindings,
        **emit_audit(
            state, node_name="d1_limit_changed",
            action="D1_RESOLVE_OK", resource_type="platform.binding",
            resource_id=pid, status="completed",
            payload={"binding_count": len(bindings)},
        ),
    }


def d2_self_excluded(state: PhaseDState) -> PhaseDState:
    """Resolve which bindings to notify of a self-exclusion event."""
    pid = state.get("person_id")
    if not pid:
        return {
            "error": {"step": "d2_self_excluded", "kind": "missing_person_id",
                      "detail": ""},
            **emit_audit(
                state, node_name="d2_self_excluded",
                action="D2_RESOLVE_FAIL", resource_type="platform.binding",
                resource_id=None, status="failed",
            ),
        }
    bindings = resolve_bindings_for_person(pid)
    return {
        "affected_bindings": bindings,
        **emit_audit(
            state, node_name="d2_self_excluded",
            action="D2_RESOLVE_OK", resource_type="platform.binding",
            resource_id=pid, status="completed",
            payload={"binding_count": len(bindings)},
        ),
    }


def d3_binding_revoked(state: PhaseDState) -> PhaseDState:
    """Resolve the single binding being revoked → its operator gets the notice."""
    bid = state.get("binding_id")
    if not bid:
        return {
            "error": {"step": "d3_binding_revoked", "kind": "missing_binding_id",
                      "detail": ""},
            **emit_audit(
                state, node_name="d3_binding_revoked",
                action="D3_RESOLVE_FAIL", resource_type="platform.binding",
                resource_id=None, status="failed",
            ),
        }
    binding = resolve_binding_by_id(bid)
    if not binding:
        return {
            "error": {"step": "d3_binding_revoked", "kind": "binding_not_found",
                      "detail": bid},
            **emit_audit(
                state, node_name="d3_binding_revoked",
                action="D3_BINDING_NOT_FOUND", resource_type="platform.binding",
                resource_id=bid, status="rejected",
            ),
        }
    return {
        "affected_bindings": [binding],
        **emit_audit(
            state, node_name="d3_binding_revoked",
            action="D3_RESOLVE_OK", resource_type="platform.binding",
            resource_id=bid, status="completed",
        ),
    }


def d4_denylist_changed(state: PhaseDState) -> PhaseDState:
    """Cache-invalidation broadcast — every active operator gets notified."""
    bindings = resolve_all_active_bindings()
    return {
        "affected_bindings": bindings,
        **emit_audit(
            state, node_name="d4_denylist_changed",
            action="D4_RESOLVE_OK", resource_type="platform.binding",
            resource_id=None, status="completed",
            payload={"binding_count": len(bindings)},
        ),
    }


# ─── Shared fan-out node ─────────────────────────────────────────────────


def fan_out_webhooks(state: PhaseDState) -> PhaseDState:
    """Sign + deliver one webhook per affected binding. Resilient — one
    binding's failure does not block the next; per-attempt status is
    recorded so a retry sweep (Phase D v2) can pick up failures."""
    if state.get("error"):
        return {}

    bindings = state.get("affected_bindings") or []
    if not bindings:
        return emit_audit(
            state, node_name="fan_out_webhooks",
            action="D_FANOUT_NO_TARGETS", resource_type="phase_d",
            resource_id=None, status="completed",
            payload={"reason": "no bindings affected"},
        )

    body_dict = {
        "event_type":      state.get("event_type"),
        "workflow_run_id": state.get("workflow_run_id"),
        "person_id":       state.get("person_id"),
        "binding_id":      state.get("binding_id"),
        "event_payload":   state.get("event_payload") or {},
    }
    body = json.dumps(body_dict, default=str, sort_keys=True).encode()

    attempts: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    skipped = 0
    for b in bindings:
        url = b.get("api_endpoint")
        headers = sign_webhook_payload(body, b.get("webhook_secret_id"))
        result = deliver_webhook(url, headers, body)
        status = result.get("status")
        attempts.append({
            "binding_id":   b.get("binding_id"),
            "operator_id":  b.get("operator_id"),
            "operator_name": b.get("operator_name"),
            "url":          url,
            "status":       status,
            "http_status":  result.get("http_status"),
            "detail":       result.get("detail"),
        })
        if status == "delivered":
            succeeded += 1
        elif status in ("stubbed", "no_endpoint"):
            skipped += 1
        else:
            failed += 1

    return {
        "webhook_attempts": attempts,
        "webhook_succeeded": succeeded,
        "webhook_failed": failed,
        "webhook_skipped": skipped,
        **emit_audit(
            state, node_name="fan_out_webhooks",
            action="D_FANOUT_DONE", resource_type="phase_d",
            resource_id=None, status="completed",
            payload={
                "total":   len(bindings),
                "succeeded": succeeded,
                "failed":    failed,
                "skipped":   skipped,
            },
        ),
    }


# ─── Final summary node ──────────────────────────────────────────────────


def summarise_broadcast(state: PhaseDState) -> PhaseDState:
    return emit_audit(
        state, node_name="summarise_broadcast",
        action="D_BROADCAST_SUMMARY",
        resource_type="phase_d",
        resource_id=None,
        status="completed",
        payload={
            "event_type": state.get("event_type"),
            "succeeded":  state.get("webhook_succeeded", 0),
            "failed":     state.get("webhook_failed", 0),
            "skipped":    state.get("webhook_skipped", 0),
        },
    )
