"""Shared audit-emission helpers for Phase A nodes.

Every Phase A node writes one row to `audit.event_log` via the same
hash-chain primitive the governor graph already uses. Centralising the
emit_audit_* shape here keeps the chain consistent and makes node code
read as workflow logic instead of audit plumbing.
"""

from __future__ import annotations

from typing import Any

from vm.audit.hash_chain import append_event
from vm.workflows.phase_a.state import NodeStatus, PhaseAState


def emit_audit(
    state: PhaseAState,
    *,
    node_name: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    status: NodeStatus,
    payload: dict[str, Any] | None = None,
) -> PhaseAState:
    """Write one audit row + record per-node status into state.

    Returns a state slice (LangGraph reducer convention) — never mutates
    the input. `step_statuses` and `audit_event_ids` are appended-to
    rather than overwritten so the run history is complete.
    """
    # audit.actor_type_t enum accepts only: customer, operator, underwriter,
    # system, regulator. Workflow-emitted rows use 'system' with the
    # workflow label in payload.workflow.
    row = append_event(
        actor_type=state.get("actor_type") or "system",
        actor_id=state.get("actor_id") or "phase_a_workflow",
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        payload={
            "trigger": state.get("trigger"),
            "node_name": node_name,
            "workflow_run_id": state.get("workflow_run_id"),
            "step_status": status,
            **(payload or {}),
        },
    )

    new_audit_ids = list(state.get("audit_event_ids") or [])
    seq = row.get("sequence_no")
    if seq is not None:
        new_audit_ids.append(str(seq))

    new_statuses = dict(state.get("step_statuses") or {})
    new_statuses[node_name] = status

    return {
        "audit_event_ids": new_audit_ids,
        "step_statuses": new_statuses,
    }
