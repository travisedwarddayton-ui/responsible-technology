"""HTTP router for the decisions API.

Endpoints in this commit:
  POST /v1/decisions/{event_id}/explain

The handler invokes the compiled LangGraph and maps typed
`DecisionError` exceptions to the right HTTP status:
  - EventNotFoundError    → 404
  - ChainIntegrityError   → 422 (with breaks[] payload)
  - ExplainDisabledError  → 503

Gated by `VM_DECISIONS_REPLAY_ENABLED=1` (default off — dark launch).
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import logging
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, Field

from vm.decisions.errors import (
    ChainIntegrityError,
    DecisionError,
    EventNotFoundError,
    ExplainDisabledError,
)
from vm.decisions.explain import get_explain_graph

log = logging.getLogger("vm.service.decisions")
router = APIRouter(prefix="/v1/decisions", tags=["decisions"])


# Feature flag — gated off by default so we can ship the code dark and
# flip it per-environment once the differential ledger is clean.
def _enabled() -> bool:
    return os.getenv("VM_DECISIONS_REPLAY_ENABLED", "0") not in ("0", "false", "")


# ── Response shapes ────────────────────────────────────────────────────


class ContributingRule(BaseModel):
    id: str
    name: str | None = None
    tier: int | None = None
    effect: str | None = None
    priority: int | None = None
    status: str | None = None
    version: int | None = None
    condition_dsl: str | None = None
    description: str | None = None
    threshold_provenance: str | None = None


class ReasonCode(BaseModel):
    code: str | None = None
    description: str | None = None
    ecoa_category: str | None = None


class Citation(BaseModel):
    source: str | None = None
    title: str | None = None
    url: str | None = None
    retrieved_at: str | None = None


class Jurisdiction(BaseModel):
    code: str | None = None
    name: str | None = None
    regulator: str | None = None


class DifferentialResult(BaseModel):
    agreed: bool
    legacy_summary: dict[str, Any] = Field(default_factory=dict)
    diffs: list[str] = Field(default_factory=list)


class ExplainResponse(BaseModel):
    event_id: str
    chain_intact: bool
    replay_mode: str = Field(
        ...,
        description=(
            "'byte-identical' if the limit_event row carries both "
            "rule_versions_hash and compiled_artifact_id (post-ADR-015 "
            "decision); 'best-effort-version-unknown' if either is NULL "
            "(legacy decision, pre-ADR-015)."
        ),
    )
    rule_versions_hash: str | None = None
    compiled_artifact_id: str | None = None
    limit_event: dict[str, Any]
    winning_rule: ContributingRule | dict[str, Any]
    contributing_rules: list[ContributingRule]
    reason_codes: list[ReasonCode]
    citations: list[Citation]
    jurisdictions: list[Jurisdiction]
    feature_snapshot: dict[str, Any]
    notice: str
    differential: DifferentialResult
    audit_chain_segment: list[dict[str, Any]] = Field(default_factory=list)


# ── Route ──────────────────────────────────────────────────────────────


def _run_explain(event_id: str) -> ExplainResponse:
    """Shared handler — both the canonical POST and the audit-shaped GET
    alias funnel here so there's exactly one code path the trust
    contract has to hold for."""
    if not _enabled():
        raise HTTPException(
            503,
            "explain endpoint disabled — set VM_DECISIONS_REPLAY_ENABLED=1 to enable",
        )

    graph = get_explain_graph()
    initial: dict[str, Any] = {"event_id": event_id}

    try:
        final = graph.invoke(initial)
    except DecisionError as e:
        detail: dict[str, Any] = {"error": type(e).__name__, "message": str(e)}
        if isinstance(e, ChainIntegrityError):
            detail["breaks"] = e.breaks
        raise HTTPException(e.http_status, detail) from e
    except Exception as e:  # genuinely unexpected
        log.exception("explain graph crashed on event_id=%s", event_id)
        raise HTTPException(500, f"explain failed: {e!s}") from e

    rvh = final.get("rule_versions_hash")
    cai = final.get("compiled_artifact_id")
    replay_mode = (
        "byte-identical" if (rvh and cai) else "best-effort-version-unknown"
    )

    return ExplainResponse(
        event_id=event_id,
        chain_intact=bool(final.get("chain_intact")),
        replay_mode=replay_mode,
        rule_versions_hash=rvh,
        compiled_artifact_id=cai,
        limit_event=final.get("limit_event") or {},
        winning_rule=final.get("winning_rule") or {},
        contributing_rules=final.get("contributing_rules") or [],
        reason_codes=final.get("reason_codes") or [],
        citations=final.get("citations") or [],
        jurisdictions=final.get("jurisdictions") or [],
        feature_snapshot=final.get("feature_snapshot") or {},
        notice=final.get("notice") or "",
        differential=final.get("differential") or {"agreed": True, "diffs": []},
        audit_chain_segment=final.get("audit_chain_segment") or [],
    )


# ── Canonical endpoint (commits 1-4) ───────────────────────────────────


@router.post("/{event_id}/explain", response_model=ExplainResponse)
def explain(event_id: str = Path(..., description="credit.limit_event.event_id")) -> ExplainResponse:
    """Replay a decision through the compiled LangGraph and render an
    ECOA Reg B notice with full citation chain + differential against
    the legacy Python explainer.

    Trust-contract guarantees enforced here:
      - The full `audit.event_log` hash chain is verified BEFORE any
        rendered text is returned. A break anywhere = HTTP 422.
      - Every contributing rule is walked node-by-node (no aggregate
        super-node); each rule's CARRIES/CITES/GOVERNED_BY edges are
        materialised separately so a regulator can inspect each step.
      - Disagreement with the legacy implementation is recorded to
        `audit.explain_divergence` and surfaced in the response.
    """
    return _run_explain(event_id)


# ── Audit-shaped GET alias per ADR-016 ────────────────────────────────
#
# A second router is mounted at `/v1/audit/limit-event` to serve the
# alternate path called out in `docs/architecture.md` §10:
#     GET /audit/limit-event/{id}/explain
# We host it under `/v1/` for consistency with the rest of the API
# surface; the architecture doc's bare-prefix path is updated to match
# in the v0.3 amendment. Both URLs hit `_run_explain()` — one
# implementation, two URLs.

audit_router = APIRouter(prefix="/v1/audit/limit-event", tags=["decisions"])


@audit_router.get("/{event_id}/explain", response_model=ExplainResponse)
def explain_audit_alias(
    event_id: str = Path(..., description="credit.limit_event.event_id"),
) -> ExplainResponse:
    """Audit-shaped alias of POST /v1/decisions/{event_id}/explain.

    Per `docs/architecture.md` §10 the regulator/operator-facing URL is
    `/audit/limit-event/{id}/explain`. We expose both the audit-shaped
    GET (this) and the action-shaped POST (above) — same handler, same
    response, same trust contract.
    """
    return _run_explain(event_id)


# ── LIVE-mode dry run (commit 10 — POST /v1/decisions/simulate) ───────
#
# Same compiled LangGraph as the production hot path, run with
# `simulate=True` so no `credit.limit_event` row is written. Used by:
#   - analysts validating a new rule before it goes live
#   - operator-portal "what would this person's limit be at $X?" UIs
#   - the future i2c shadow-test path (C11+)
#
# Routes through PersonRouter so reads land in the right
# `vm_person_<uuid>` (ADR-017). Output is identical-shaped to the
# i2c webhook's `AuthResponse` minus the `auth_request_id` field.

from uuid import UUID  # noqa: E402  — kept local to the simulate block

from vm.db import scoped_dsn  # noqa: E402
from vm.decisions.decide import get_decide_graph  # noqa: E402
from vm.router import PersonRouter, RoutingError  # noqa: E402
from vm.router.person_router import _person_dsn_for  # noqa: E402

_simulate_router_singleton: PersonRouter | None = None


def _router() -> PersonRouter:
    """Lazy-init the PersonRouter so importing this module doesn't
    open a FalkorDB connection (matters for unit-test contexts)."""
    global _simulate_router_singleton
    if _simulate_router_singleton is None:
        _simulate_router_singleton = PersonRouter()
    return _simulate_router_singleton


class SimulateRequest(BaseModel):
    person_id: UUID
    amount: float = Field(
        ..., gt=0,
        description="Drawdown amount in major units (dollars), not minor.",
    )
    jurisdiction: str = Field(
        default=DEFAULT_JURISDICTION,
        description="Jurisdiction code the rules engine filters by.",
    )
    actor_id: str = Field(
        default="simulate:anonymous",
        description=(
            "Audit field — `simulate:<analyst_id>` is the convention. "
            "Lands in the divergence ledger if shadow-mode is on."
        ),
    )


class SimulateResponse(BaseModel):
    decision: str
    reason_code: str | None = None
    winning_rule_id: str | None = None
    winning_rule_name: str | None = None
    contributing_rule_ids: list[str] = Field(default_factory=list)
    shadow_rule_ids: list[str] = Field(default_factory=list)
    feature_snapshot: dict[str, Any] = Field(default_factory=dict)
    rule_versions_hash: str | None = None
    compiled_artifact_id: str | None = None
    simulated: bool = True


@router.post("/simulate", response_model=SimulateResponse)
def simulate(req: SimulateRequest) -> SimulateResponse:
    """Run the LIVE decision graph in dry-run mode for a Person.

    No `credit.limit_event` row is written; no `audit.event_log` row
    is appended; the graph still computes the same decision the
    production hot path would compute against the same inputs.

    Trust-contract clauses honoured (ADR-015):
      - The compiled-artifact identifier returned in the response
        is the same one the production decision would have written
        to `credit.limit_event.compiled_artifact_id`.
      - No LLM is invoked anywhere in the graph.
      - PersonRouter refuses if the person is unknown or forgotten —
        no fall-through to a default connection.
    """
    # 1 ── Route to the per-person DB
    try:
        dbname = _router().dbname_for("CreditFacility", person_id=req.person_id)
    except RoutingError as e:
        raise HTTPException(status_code=404, detail=f"route: {e}") from e

    person_dsn = _person_dsn_for(dbname)
    graph = get_decide_graph()

    # 2 ── Invoke the graph under the per-person DSN
    with scoped_dsn(person_dsn):
        try:
            final = dict(graph.invoke({
                "person_id":    str(req.person_id),
                "event_ctx":    {"drawdown": {"amount": float(req.amount)}},
                "jurisdiction": req.jurisdiction,
                "actor_id":     req.actor_id,
                "simulate":     True,
            }))
        except DecisionError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e

    winning = final.get("winning_rule") or {}
    contributing = (final.get("tier1_firings") or []) + (final.get("tier2_firings") or [])
    return SimulateResponse(
        decision               = final.get("decision", "AUTHORISE"),
        reason_code            = final.get("reason_code"),
        winning_rule_id        = winning.get("rule_id"),
        winning_rule_name      = winning.get("rule_name"),
        contributing_rule_ids  = [f.get("rule_id") for f in contributing if f.get("rule_id")],
        shadow_rule_ids        = [f.get("rule_id") for f in final.get("shadow_firings") or []
                                  if f.get("rule_id")],
        feature_snapshot       = final.get("feature_snapshot") or {},
        rule_versions_hash     = final.get("rule_versions_hash"),
        compiled_artifact_id   = final.get("compiled_artifact_id"),
        simulated              = True,
    )
