"""Audit emission for Phase D nodes."""

from __future__ import annotations

from typing import Any

from vm.audit.hash_chain import append_event
from vm.workflows.phase_d.state import NodeStatus, PhaseDState


def emit_audit(
    state: PhaseDState,
    *,
    node_name: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    status: NodeStatus,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = append_event(
        actor_type="system",
        actor_id=state.get("workflow_run_id") or "phase_d",
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        payload={
            "node_name": node_name,
            "event_type": state.get("event_type"),
            "workflow_run_id": state.get("workflow_run_id"),
            "step_status": status,
            **(payload or {}),
        },
    )
    new_ids = list(state.get("audit_event_ids") or [])
    seq = row.get("sequence_no")
    if seq is not None:
        new_ids.append(str(seq))
    new_statuses = dict(state.get("step_statuses") or {})
    new_statuses[node_name] = status
    return {"audit_event_ids": new_ids, "step_statuses": new_statuses}
