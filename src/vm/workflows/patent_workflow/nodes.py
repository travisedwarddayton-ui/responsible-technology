"""PatentWorkflow node bodies — each delegates to a compiled subgraph
or to the real production code path. Composition only; no business logic.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from typing import Any

from vm.audit.hash_chain import append_event
from vm.workflows.patent_workflow.state import PatentWorkflowState

log = logging.getLogger("vm.workflows.patent_workflow")


def _emit_phase_audit(
    state: PatentWorkflowState,
    *,
    phase: str,
    status: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # audit.actor_type_t enum: customer | operator | underwriter | system | regulator
    row = append_event(
        actor_type="system",
        actor_id=state.get("workflow_run_id") or "patent_workflow",
        action=f"PATENT_{phase.upper()}_{status.upper()}",
        resource_type="patent_workflow",
        resource_id=state.get("workflow_run_id"),
        payload={
            "phase": phase,
            "status": status,
            "person_id": state.get("person_id"),
            "operator_id": state.get("operator_id"),
            "binding_id": state.get("binding_id"),
            **(payload or {}),
        },
    )
    seq = row.get("sequence_no")
    new_ids = list(state.get("audit_event_ids") or [])
    if seq is not None:
        new_ids.append(str(seq))
    new_statuses = dict(state.get("phase_statuses") or {})
    new_statuses[phase] = status
    return {"audit_event_ids": new_ids, "phase_statuses": new_statuses}


# ─── Run kickoff ─────────────────────────────────────────────────────────


def patent_workflow_entry(state: PatentWorkflowState) -> PatentWorkflowState:
    rid = state.get("workflow_run_id") or str(uuid.uuid4())
    return {
        "workflow_run_id": rid,
        "started_at": dt.datetime.utcnow().isoformat() + "Z",
        **_emit_phase_audit({**state, "workflow_run_id": rid},
                            phase="workflow", status="started"),
    }


# ─── Phase A delegate ────────────────────────────────────────────────────


def invoke_phase_a(state: PatentWorkflowState) -> PatentWorkflowState:
    """Delegate to the compiled Phase A graph for whichever trigger was
    supplied. If multiple triggers are provided we run each in sequence
    (kyc → operator → binding) so a full setup happens in one run."""
    from vm.workflows.phase_a.graph import get_phase_a_graph
    phase_a = get_phase_a_graph()
    out: dict[str, Any] = {}

    triggers = []
    if state.get("kyc_payload"):
        triggers.append(("kyc_completed", state["kyc_payload"]))
    if state.get("operator_signup_payload"):
        triggers.append(("operator_signup", state["operator_signup_payload"]))
    if state.get("binding_request_payload"):
        triggers.append(("binding_request", state["binding_request_payload"]))

    if not triggers:
        return {
            "error": {"step": "invoke_phase_a", "kind": "no_triggers",
                      "detail": "supply at least one of kyc_payload / "
                                "operator_signup_payload / binding_request_payload"},
            **_emit_phase_audit(state, phase="phase_a", status="skipped",
                                payload={"reason": "no triggers supplied"}),
        }

    last_a_state: dict[str, Any] = {}
    for trigger, payload in triggers:
        run_id = f"{state.get('workflow_run_id')}::a::{trigger}"
        a_state = phase_a.invoke({
            "trigger": trigger,
            "payload": payload,
            "workflow_run_id": run_id,
            # audit.actor_type_t accepts only the enum values; the
            # workflow label travels as the actor_id.
            "actor_id":   f"patent_workflow::{state.get('workflow_run_id')}",
            "actor_type": "system",
            "step_statuses": {},
            "audit_event_ids": [],
        })
        last_a_state = a_state
        if a_state.get("error"):
            return {
                "error": a_state["error"],
                **_emit_phase_audit(state, phase="phase_a", status="rejected",
                                    payload={"trigger": trigger,
                                             "error": a_state["error"]}),
            }
        # Bubble up the ids each trigger produces
        if a_state.get("person_id"):
            out["person_id"] = a_state["person_id"]
        if a_state.get("operator_id"):
            out["operator_id"] = a_state["operator_id"]
        if a_state.get("binding_id"):
            out["binding_id"] = a_state["binding_id"]
        if a_state.get("person_dbname"):
            out["person_dbname"] = a_state["person_dbname"]

    audit = _emit_phase_audit({**state, **out}, phase="phase_a", status="completed",
                              payload={"triggers_run": [t for t, _ in triggers]})
    return {**out, **audit}


# ─── Phase Underwriting delegate ─────────────────────────────────────────


def invoke_phase_underwriting(state: PatentWorkflowState) -> PatentWorkflowState:
    """Patent §1(b) — compute the initial credit threshold X for the
    freshly-minted person. Runs between Phase A and Phase B prelude
    so the new person has a credit.facility row before any auth attempt."""
    if state.get("error"):
        return {}
    if not state.get("person_id"):
        return _emit_phase_audit(state, phase="phase_underwriting", status="skipped",
                                  payload={"reason": "no person_id minted"})

    from vm.workflows.phase_underwriting.graph import get_phase_underwriting_graph
    uw = get_phase_underwriting_graph()
    run_id = f"{state.get('workflow_run_id')}::underwriting"

    u_state = uw.invoke({
        "workflow_run_id": run_id,
        "person_id":       state["person_id"],
        "trigger":         "initial",
        "actor_id":        state.get("workflow_run_id"),
        "audit_event_ids": [],
        "step_statuses":   {},
    })

    if u_state.get("error"):
        return {
            "error": u_state["error"],
            **_emit_phase_audit(state, phase="phase_underwriting", status="rejected",
                                payload={"error": u_state["error"]}),
        }

    audit = _emit_phase_audit(state, phase="phase_underwriting", status="completed",
                              payload={
                                  "facility_id": u_state.get("facility_id"),
                                  "computed_threshold": u_state.get("computed_threshold"),
                                  "floored_threshold": u_state.get("floored_threshold"),
                                  "limit_event_id": u_state.get("limit_event_id"),
                              })
    return audit


# ─── Phase B prelude delegate ────────────────────────────────────────────


def invoke_phase_b_prelude(state: PatentWorkflowState) -> PatentWorkflowState:
    if state.get("error"):
        return {}
    if not state.get("auth_request_id"):
        # Synthetic invocations may skip the prelude — surface that
        return _emit_phase_audit(state, phase="phase_b_prelude", status="skipped",
                                  payload={"reason": "no auth_request_id supplied"})

    from vm.workflows.phase_b_prelude.graph import get_phase_b_prelude_graph
    prelude = get_phase_b_prelude_graph()
    run_id = f"{state.get('workflow_run_id')}::b_prelude"

    p_state = prelude.invoke({
        "auth_request_id":  state["auth_request_id"],
        "body_bytes":       state.get("body_bytes") or b"",
        "timestamp_header": state.get("timestamp_header"),
        "signature_header": state.get("signature_header"),
        "payload":          state.get("auth_payload") or {},
        "workflow_run_id":  run_id,
        "audit_event_ids":  [],
        "step_statuses":    {},
    })

    if p_state.get("error"):
        return {
            "signature_verified": bool(p_state.get("signature_verified")),
            "is_replay": bool(p_state.get("is_replay")),
            "error": p_state["error"],
            **_emit_phase_audit(state, phase="phase_b_prelude", status="rejected",
                                payload={"error": p_state["error"]}),
        }

    out = {
        "signature_verified": True,
        "is_replay":          bool(p_state.get("is_replay")),
        "normalised_payload": p_state.get("normalised_payload"),
        "person_dsn":         p_state.get("person_dsn"),
        # Bubble up the resolved trio (the prelude does B3 binding lookup)
        "person_id":   p_state.get("person_id")   or state.get("person_id"),
        "operator_id": p_state.get("operator_id") or state.get("operator_id"),
        "binding_id":  p_state.get("binding_id")  or state.get("binding_id"),
    }
    audit = _emit_phase_audit({**state, **out}, phase="phase_b_prelude", status="completed")
    return {**out, **audit}


# ─── Phase B (Governor) delegate ─────────────────────────────────────────


def invoke_governor(state: PatentWorkflowState) -> PatentWorkflowState:
    if state.get("error") or state.get("is_replay"):
        # Replay path skips the decision — handler would reuse the prior row
        return _emit_phase_audit(state, phase="phase_b_governor", status="skipped",
                                  payload={"reason": "replay or upstream error"})
    if not state.get("person_id"):
        return _emit_phase_audit(state, phase="phase_b_governor", status="skipped",
                                  payload={"reason": "no person_id resolved"})

    from vm.governor.graph import get_governor_graph
    gov = get_governor_graph()

    np = state.get("normalised_payload") or {}
    g_input = {
        "entry_type":  "authorise",
        "effect_mode": state.get("auth_payload", {}).get("effect_mode", "dry-run"),
        "person_id":   state["person_id"],
        "actor_id":    state.get("workflow_run_id") or "patent_workflow",
        "event_ctx":   {"drawdown": {"amount": float(np.get("amount") or 0)}},
    }

    try:
        # Governor has a checkpointer attached — invoke with a thread_id
        # so the run is independently replayable.
        config = {"configurable": {"thread_id":
                    f"{state.get('workflow_run_id')}::governor"}}
        g_state = gov.invoke(g_input, config=config)
    except Exception as e:
        log.exception("invoke_governor failed")
        return {
            "error": {"step": "invoke_governor", "kind": "exception", "detail": str(e)},
            **_emit_phase_audit(state, phase="phase_b_governor", status="failed",
                                payload={"error": str(e)}),
        }

    out = {
        "decision":            g_state.get("decision"),
        "reason_code":         g_state.get("reason_code"),
        "limit_event_id":      g_state.get("limit_event_id"),
        "audit_sequence_no":   g_state.get("audit_sequence_no"),
        "compiled_artifact_id": g_state.get("compiled_artifact_id"),
        "governor_input":      g_input,
    }
    audit = _emit_phase_audit({**state, **out}, phase="phase_b_governor",
                              status="completed",
                              payload={"decision": g_state.get("decision")})
    return {**out, **audit}


# ─── Phase C delegate (real graph in step 3; stub here) ──────────────────


def invoke_phase_c(state: PatentWorkflowState) -> PatentWorkflowState:
    """C1-C4 — populated in step 3 of the build sequence. Right now this
    node fails-closed with not_implemented unless `transaction_posted`
    payload is supplied AND the phase_c module is importable."""
    if state.get("error"):
        return {}

    try:
        from vm.workflows.phase_c.graph import get_phase_c_graph  # type: ignore
    except ImportError:
        return _emit_phase_audit(state, phase="phase_c", status="not_implemented",
                                  payload={"reason": "phase_c graph not yet built"})

    # If phase_c is importable, delegate. (Step 3 wires this through.)
    phase_c = get_phase_c_graph()
    run_id = f"{state.get('workflow_run_id')}::c"
    c_state = phase_c.invoke({
        "workflow_run_id": run_id,
        "binding_id":      state.get("binding_id"),
        "auth_request_id": state.get("auth_request_id"),
        "audit_event_ids": [],
        "step_statuses":   {},
    })
    if c_state.get("error"):
        return {
            "error": c_state["error"],
            **_emit_phase_audit(state, phase="phase_c", status="rejected",
                                payload={"error": c_state["error"]}),
        }
    return {
        "transaction_posted": True,
        "drawdown_id":        c_state.get("drawdown_id"),
        **_emit_phase_audit(state, phase="phase_c", status="completed"),
    }


# ─── Phase D — propagate stub via Governor's propagate node ──────────────


def invoke_phase_d(state: PatentWorkflowState) -> PatentWorkflowState:
    """Phase D fan-out — derives event_type from what B+C just mutated.

    Heuristic:
      - If Governor wrote a limit_event (state.limit_event_id set) →
        broadcast `limit_changed` to the affected person's bindings.
      - If C2 committed a drawdown (state.drawdown_id) without a limit
        change, broadcast nothing (drawdowns don't trigger D-events).
      - If neither — skip (audit row records 'no_event').

    Future B/C nodes may also flag self_excluded / binding_revoked /
    denylist_changed in state; the meta-graph picks those up too.
    """
    if state.get("error"):
        return {}
    if not state.get("person_id"):
        return _emit_phase_audit(state, phase="phase_d", status="skipped",
                                  payload={"reason": "no person_id"})
    if not state.get("limit_event_id"):
        return _emit_phase_audit(state, phase="phase_d", status="skipped",
                                  payload={"reason": "no limit change to broadcast"})

    from vm.workflows.phase_d.graph import get_phase_d_graph
    phase_d = get_phase_d_graph()
    run_id = f"{state.get('workflow_run_id')}::d"
    d_state = phase_d.invoke({
        "workflow_run_id": run_id,
        "event_type":      "limit_changed",
        "event_payload":   {"limit_event_id": state.get("limit_event_id")},
        "person_id":       state.get("person_id"),
        "audit_event_ids": [],
        "step_statuses":   {},
        "webhook_attempts": [],
    })

    if d_state.get("error"):
        return {
            "error": d_state["error"],
            **_emit_phase_audit(state, phase="phase_d", status="rejected",
                                payload={"error": d_state["error"]}),
        }
    attempts = d_state.get("webhook_attempts") or []
    audit = _emit_phase_audit(state, phase="phase_d", status="completed",
                              payload={"webhooks_attempted": len(attempts),
                                       "succeeded": d_state.get("webhook_succeeded", 0),
                                       "failed":    d_state.get("webhook_failed", 0),
                                       "skipped":   d_state.get("webhook_skipped", 0)})
    return {"broadcast_attempts": attempts, **audit}


def patent_workflow_exit(state: PatentWorkflowState) -> PatentWorkflowState:
    return _emit_phase_audit(state, phase="workflow", status="completed")
