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
