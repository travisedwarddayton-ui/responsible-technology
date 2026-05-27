"""HTTP surface for patent-workflow graphs.

POST /v1/workflows/phase_a/execute  — invoke Phase A with a trigger payload
POST /v1/workflows/phase_a/qa       — run QA against the compiled Phase A graph
GET  /v1/workflows/phase_a/qa/runs/{qa_run_id}/report
                                    — fetch the markdown report by run id

All routes are unauthenticated in v1; per the security review for the
GeoComply public surface, lock these down with the demo-token middleware
before exposing publicly.
"""

from __future__ import annotations

import logging
import pathlib
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from vm.workflows.patent_workflow.graph import get_patent_workflow_graph
from vm.workflows.phase_a.graph import get_phase_a_graph
from vm.workflows.phase_a_qa.graph import get_phase_a_qa_graph
from vm.workflows.phase_b_prelude.graph import get_phase_b_prelude_graph
from vm.workflows.phase_b_prelude_qa.graph import get_phase_b_prelude_qa_graph
from vm.workflows.phase_b_qa.graph import get_phase_b_qa_graph
from vm.workflows.phase_c.graph import get_phase_c_graph
from vm.workflows.phase_c_qa.graph import get_phase_c_qa_graph
from vm.workflows.phase_d.graph import get_phase_d_graph
from vm.workflows.phase_d_qa.graph import get_phase_d_qa_graph
from vm.workflows.phase_underwriting.graph import get_phase_underwriting_graph
from vm.workflows.phase_underwriting_qa.graph import get_phase_underwriting_qa_graph
from vm.workflows.qa_orchestrator.graph import get_qa_orchestrator_graph

log = logging.getLogger("vm.service.routers.workflows")
router = APIRouter(prefix="/v1/workflows", tags=["workflows"])


# ─── Phase A execute ─────────────────────────────────────────────────────


class PhaseAExecuteRequest(BaseModel):
    trigger: str = Field(..., description="kyc_completed | operator_signup | binding_request")
    payload: dict[str, Any]
    actor_id: str | None = None
    actor_type: str | None = None


class PhaseAExecuteResponse(BaseModel):
    workflow_run_id: str
    trigger: str
    step_statuses: dict[str, str]
    audit_event_ids: list[str]
    person_id: str | None = None
    operator_id: str | None = None
    binding_id: str | None = None
    credential_status: str | None = None
    operator_review_decision: str | None = None
    error: dict[str, Any] | None = None


@router.post("/phase_a/execute", response_model=PhaseAExecuteResponse)
def execute_phase_a(req: PhaseAExecuteRequest):
    """Invoke the Phase A graph with the given trigger payload.

    Returns the terminal state including step_statuses (per-node) and
    audit_event_ids (one row per emit_audit). Errors surface as state.error
    rather than HTTP 5xx — the audit row is still written, so the run
    is replayable from the checkpoint."""
    graph = get_phase_a_graph()
    run_id = str(uuid.uuid4())
    initial = {
        "trigger": req.trigger,
        "payload": req.payload,
        "workflow_run_id": run_id,
        "actor_id": req.actor_id,
        "actor_type": req.actor_type,
        "step_statuses": {},
        "audit_event_ids": [],
    }

    try:
        final = graph.invoke(initial)
    except ValueError as e:
        # router rejects bad triggers
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        log.exception("phase_a.execute crashed")
        raise HTTPException(500, f"phase_a execution failed: {e}") from e

    return PhaseAExecuteResponse(
        workflow_run_id=run_id,
        trigger=req.trigger,
        step_statuses=final.get("step_statuses") or {},
        audit_event_ids=final.get("audit_event_ids") or [],
        person_id=final.get("person_id"),
        operator_id=final.get("operator_id"),
        binding_id=final.get("binding_id"),
        credential_status=final.get("credential_status"),
        operator_review_decision=final.get("operator_review_decision"),
        error=final.get("error"),
    )


# ─── Phase A QA ──────────────────────────────────────────────────────────


class PhaseAQARequest(BaseModel):
    target: str = "phase_a"


class PhaseAQAResponse(BaseModel):
    qa_run_id: str
    target: str
    fidelity_score: float | None
    summary: dict[str, int] | None
    report_path: str | None
    falkordb_findings_written: int | None
    findings_count: int


@router.post("/phase_a/qa", response_model=PhaseAQAResponse)
def run_phase_a_qa(req: PhaseAQARequest):
    """Run the QA graph against the live system + the compiled Phase A
    graph descriptor. Returns the fidelity score + summary + path to the
    markdown report (and writes :QAFinding nodes to FalkorDB)."""
    graph = get_phase_a_qa_graph()
    qa_run_id = str(uuid.uuid4())
    initial = {"target": req.target, "qa_run_id": qa_run_id}

    try:
        final = graph.invoke(initial)
    except Exception as e:
        log.exception("phase_a.qa crashed")
        raise HTTPException(500, f"qa execution failed: {e}") from e

    return PhaseAQAResponse(
        qa_run_id=qa_run_id,
        target=req.target,
        fidelity_score=final.get("fidelity_score"),
        summary=final.get("summary"),
        report_path=final.get("report_path"),
        falkordb_findings_written=final.get("falkordb_findings_written"),
        findings_count=len(final.get("findings") or []),
    )


# ─── Report fetch ────────────────────────────────────────────────────────


# ─── Phase B QA ──────────────────────────────────────────────────────────


@router.post("/phase_b/qa", response_model=PhaseAQAResponse)
def run_phase_b_qa():
    """Run QA against the live Governor graph (Phase B production hot path).

    Per ADR-018 C18 the Governor is the unconditional primary; this QA
    verifies its 15-node graph against current information_schema, source
    files, and audit-emission contracts. Same fidelity-scoring shape as
    Phase A; results land in the same FalkorDB :QAFinding label so the
    chat agent can query both targets uniformly.
    """
    graph = get_phase_b_qa_graph()
    qa_run_id = str(uuid.uuid4())
    initial = {"target": "phase_b", "qa_run_id": qa_run_id}

    try:
        final = graph.invoke(initial)
    except Exception as e:
        log.exception("phase_b.qa crashed")
        raise HTTPException(500, f"qa execution failed: {e}") from e

    return PhaseAQAResponse(
        qa_run_id=qa_run_id,
        target="phase_b",
        fidelity_score=final.get("fidelity_score"),
        summary=final.get("summary"),
        report_path=final.get("report_path"),
        falkordb_findings_written=final.get("falkordb_findings_written"),
        findings_count=len(final.get("findings") or []),
    )


# ─── Phase B prelude QA ──────────────────────────────────────────────────


@router.post("/phase_b_prelude/qa", response_model=PhaseAQAResponse)
def run_phase_b_prelude_qa():
    graph = get_phase_b_prelude_qa_graph()
    qa_run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({"target": "phase_b_prelude", "qa_run_id": qa_run_id})
    except Exception as e:
        log.exception("phase_b_prelude.qa crashed")
        raise HTTPException(500, f"qa failed: {e}") from e
    return PhaseAQAResponse(
        qa_run_id=qa_run_id, target="phase_b_prelude",
        fidelity_score=final.get("fidelity_score"),
        summary=final.get("summary"),
        report_path=final.get("report_path"),
        falkordb_findings_written=final.get("falkordb_findings_written"),
        findings_count=len(final.get("findings") or []),
    )


# ─── Phase C ─────────────────────────────────────────────────────────────


class PhaseCExecuteRequest(BaseModel):
    transaction_id: str
    auth_request_id: str
    posted_amount: str
    binding_id: str | None = None


@router.post("/phase_c/execute")
def execute_phase_c(req: PhaseCExecuteRequest):
    graph = get_phase_c_graph()
    run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({
            "workflow_run_id":  run_id,
            "transaction_id":   req.transaction_id,
            "auth_request_id":  req.auth_request_id,
            "posted_amount":    req.posted_amount,
            "binding_id":       req.binding_id,
            "audit_event_ids":  [],
            "step_statuses":    {},
        })
    except Exception as e:
        log.exception("phase_c.execute crashed")
        raise HTTPException(500, f"phase_c failed: {e}") from e
    return {
        "workflow_run_id":   run_id,
        "step_statuses":     final.get("step_statuses") or {},
        "audit_event_ids":   final.get("audit_event_ids") or [],
        "drawdown_id":       final.get("drawdown_id"),
        "facility_id":       final.get("facility_id"),
        "new_outstanding":   final.get("new_outstanding"),
        "features_refreshed": final.get("features_refreshed") or [],
        "is_duplicate_post": bool(final.get("is_duplicate_post")),
        "error":             final.get("error"),
    }


@router.post("/phase_c/qa", response_model=PhaseAQAResponse)
def run_phase_c_qa():
    graph = get_phase_c_qa_graph()
    qa_run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({"target": "phase_c", "qa_run_id": qa_run_id})
    except Exception as e:
        log.exception("phase_c.qa crashed")
        raise HTTPException(500, f"qa failed: {e}") from e
    return PhaseAQAResponse(
        qa_run_id=qa_run_id, target="phase_c",
        fidelity_score=final.get("fidelity_score"),
        summary=final.get("summary"),
        report_path=final.get("report_path"),
        falkordb_findings_written=final.get("falkordb_findings_written"),
        findings_count=len(final.get("findings") or []),
    )


# ─── Phase Underwriting ──────────────────────────────────────────────────


class UnderwritingRequest(BaseModel):
    person_id: str
    trigger: str = "initial"        # initial | user_review | continuous


@router.post("/phase_underwriting/execute")
def execute_phase_underwriting(req: UnderwritingRequest):
    graph = get_phase_underwriting_graph()
    run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({
            "workflow_run_id": run_id,
            "person_id":       req.person_id,
            "trigger":         req.trigger,
            "audit_event_ids": [],
            "step_statuses":   {},
        })
    except Exception as e:
        log.exception("phase_underwriting.execute crashed")
        raise HTTPException(500, f"phase_underwriting failed: {e}") from e
    return {
        "workflow_run_id":     run_id,
        "person_id":           req.person_id,
        "step_statuses":       final.get("step_statuses") or {},
        "audit_event_ids":     final.get("audit_event_ids") or [],
        "facility_id":         final.get("facility_id"),
        "computed_threshold":  final.get("computed_threshold"),
        "floored_threshold":   final.get("floored_threshold"),
        "limit_event_id":      final.get("limit_event_id"),
        "is_initial":          final.get("is_initial"),
        "error":               final.get("error"),
    }


@router.post("/phase_underwriting/qa", response_model=PhaseAQAResponse)
def run_phase_underwriting_qa():
    graph = get_phase_underwriting_qa_graph()
    qa_run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({"target": "phase_underwriting", "qa_run_id": qa_run_id})
    except Exception as e:
        log.exception("phase_underwriting.qa crashed")
        raise HTTPException(500, f"qa failed: {e}") from e
    return PhaseAQAResponse(
        qa_run_id=qa_run_id, target="phase_underwriting",
        fidelity_score=final.get("fidelity_score"),
        summary=final.get("summary"),
        report_path=final.get("report_path"),
        falkordb_findings_written=final.get("falkordb_findings_written"),
        findings_count=len(final.get("findings") or []),
    )


# ─── Phase D ─────────────────────────────────────────────────────────────


class PhaseDExecuteRequest(BaseModel):
    event_type: str       # limit_changed | self_excluded | binding_revoked | denylist_changed
    person_id: str | None = None
    binding_id: str | None = None
    event_payload: dict[str, Any] | None = None


@router.post("/phase_d/execute")
def execute_phase_d(req: PhaseDExecuteRequest):
    graph = get_phase_d_graph()
    run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({
            "workflow_run_id":   run_id,
            "event_type":        req.event_type,
            "event_payload":     req.event_payload or {},
            "person_id":         req.person_id,
            "binding_id":        req.binding_id,
            "audit_event_ids":   [],
            "step_statuses":     {},
            "webhook_attempts":  [],
        })
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        log.exception("phase_d.execute crashed")
        raise HTTPException(500, f"phase_d failed: {e}") from e
    return {
        "workflow_run_id":   run_id,
        "event_type":        req.event_type,
        "step_statuses":     final.get("step_statuses") or {},
        "audit_event_ids":   final.get("audit_event_ids") or [],
        "affected_bindings": len(final.get("affected_bindings") or []),
        "webhook_attempts":  final.get("webhook_attempts") or [],
        "succeeded":         final.get("webhook_succeeded", 0),
        "failed":            final.get("webhook_failed", 0),
        "skipped":           final.get("webhook_skipped", 0),
        "error":             final.get("error"),
    }


@router.post("/phase_d/qa", response_model=PhaseAQAResponse)
def run_phase_d_qa():
    graph = get_phase_d_qa_graph()
    qa_run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({"target": "phase_d", "qa_run_id": qa_run_id})
    except Exception as e:
        log.exception("phase_d.qa crashed")
        raise HTTPException(500, f"qa failed: {e}") from e
    return PhaseAQAResponse(
        qa_run_id=qa_run_id, target="phase_d",
        fidelity_score=final.get("fidelity_score"),
        summary=final.get("summary"),
        report_path=final.get("report_path"),
        falkordb_findings_written=final.get("falkordb_findings_written"),
        findings_count=len(final.get("findings") or []),
    )


# ─── QA Orchestrator ─────────────────────────────────────────────────────


class QAOrchestratorRequest(BaseModel):
    targets_filter: list[str] | None = None
    only_latest_per_target: bool = True


@router.post("/qa/prioritize")
def run_qa_orchestrator(req: QAOrchestratorRequest):
    """Third-order reflection — read every :QAFinding in FalkorDB, rank
    by severity, group by target/node/kind, produce a prioritised
    refinement plan."""
    graph = get_qa_orchestrator_graph()
    run_id = str(uuid.uuid4())
    try:
        final = graph.invoke({
            "orchestrator_run_id":    run_id,
            "targets_filter":         req.targets_filter,
            "only_latest_per_target": req.only_latest_per_target,
        })
    except Exception as e:
        log.exception("qa_orchestrator crashed")
        raise HTTPException(500, f"qa_orchestrator failed: {e}") from e
    return {
        "orchestrator_run_id":     run_id,
        "severity_distribution":   final.get("severity_distribution") or {},
        "target_run_index":        final.get("target_run_index") or {},
        "ranked_count":            len(final.get("ranked_findings") or []),
        "report_path":             final.get("report_path"),
        "error":                   final.get("error"),
    }


# ─── PatentWorkflow meta-graph ───────────────────────────────────────────


class PatentWorkflowExecuteRequest(BaseModel):
    kyc_payload: dict[str, Any] | None = None
    operator_signup_payload: dict[str, Any] | None = None
    binding_request_payload: dict[str, Any] | None = None
    auth_request_id: str | None = None
    auth_payload: dict[str, Any] | None = None


@router.post("/patent/execute")
def execute_patent_workflow(req: PatentWorkflowExecuteRequest):
    """Run the canonical patent §A→B→C→D meta-graph end-to-end.

    Supply any combination of phase inputs; missing inputs cause that
    phase to be `skipped` in the audit chain (recorded honestly, not
    silently). Audit rows for every phase boundary land in
    `audit.event_log` with the workflow_run_id so a single SQL query
    reconstructs the full trace.
    """
    graph = get_patent_workflow_graph()
    run_id = str(uuid.uuid4())
    initial = {
        "workflow_run_id": run_id,
        "phase_statuses":  {},
        "audit_event_ids": [],
        **req.model_dump(exclude_none=True),
    }
    try:
        final = graph.invoke(initial)
    except Exception as e:
        log.exception("patent_workflow.execute crashed")
        raise HTTPException(500, f"patent_workflow failed: {e}") from e
    return {
        "workflow_run_id":  run_id,
        "phase_statuses":   final.get("phase_statuses") or {},
        "audit_event_ids":  final.get("audit_event_ids") or [],
        "person_id":        final.get("person_id"),
        "operator_id":      final.get("operator_id"),
        "binding_id":       final.get("binding_id"),
        "decision":         final.get("decision"),
        "limit_event_id":   final.get("limit_event_id"),
        "drawdown_id":      final.get("drawdown_id"),
        "error":            final.get("error"),
    }


# ─── Report fetch (unified across phases) ────────────────────────────────


@router.get("/qa/runs/{qa_run_id}/report")
def get_qa_report(qa_run_id: str):
    """Retrieve a previously-emitted markdown report, any target.

    Scans known emit dirs for *_qa_*.md files containing the qa_run_id
    string in their body (the persistence layer writes the run_id into
    the report header). Phase A reports + Phase B reports + future
    phases all resolve here."""
    candidates = [pathlib.Path("/app/docs/qa"), pathlib.Path("/tmp/vm_qa")]
    for d in candidates:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*_qa_*.md"), reverse=True):
            text = f.read_text(encoding="utf-8")
            if qa_run_id in text:
                return {"qa_run_id": qa_run_id, "path": str(f), "body": text}
    raise HTTPException(404, f"no QA report found for run_id {qa_run_id}")


@router.get("/phase_a/qa/runs/{qa_run_id}/report", deprecated=True)
def get_phase_a_qa_report_legacy(qa_run_id: str):
    """Backward-compatible alias for the unified /qa/runs/.../report path."""
    return get_qa_report(qa_run_id)
