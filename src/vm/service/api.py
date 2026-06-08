"""Decision Service — FastAPI app exposing the 5 spec §5.2 endpoints.

Endpoints (all under /v1/wallets/{binding_id}/...):
    POST   authorise   — reserve funds for a bet
    POST   settle      — commit win/loss
    POST   cancel      — release a hold
    GET    balance     — available credit + cash
    POST   revoke      — operator-initiated unbind

Plus admin:
    POST   /v1/admin/rules/reload     — reload from FalkorDB
    GET    /healthz
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import logging
import pathlib
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Header, Path
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from vm.audit import append_event
from vm.chat.server import router as chat_router
from vm.db import cursor
from vm.evaluator import Evaluator
from vm.evaluator.loader import load_rules
from vm.features.cache import FeatureCache
from vm.service.auth import authenticate, revoke as revoke_binding
from vm.service.routers.decisions import (
    audit_router as decisions_audit_router,
    router as decisions_router,
)
from vm.service.routers.graphs import router as graphs_router
from vm.service.routers.i2c import router as i2c_router
from vm.service.routers.workflows import router as workflows_router

log = logging.getLogger("vm.service")
app = FastAPI(title="Virtual Marker Decision Service", version="0.1.0")

# Chat backend
app.include_router(chat_router)

# ADR-015 — LangGraph-backed decision endpoints (replay mode = explain).
# Gated by VM_DECISIONS_REPLAY_ENABLED at request time so the route is
# always mounted (OpenAPI shows it) but returns 503 until enabled.
app.include_router(decisions_router)

# ADR-016 — audit-shaped GET alias at /v1/audit/limit-event/{id}/explain.
# Same handler, same trust contract, different URL for the regulator/
# operator-facing audit-query naming.
app.include_router(decisions_audit_router)

# ADR-017 hot path — POST /webhooks/i2c/decision is what i2c calls on
# every authorisation. The router resolves card_token → person_id via
# vm_platform, then PersonRouter scopes the decision write into the
# right vm_person_<uuid>. HMAC-verified; idempotent on auth_request_id.
app.include_router(i2c_router)

# Patent-workflow LangGraphs (Phase A + Phase A QA).
# POST /v1/workflows/phase_a/execute     — invoke Phase A
# POST /v1/workflows/phase_a/qa          — run QA against the compiled graph
# GET  /v1/workflows/phase_a/qa/runs/{id}/report
app.include_router(workflows_router)

# Workflow inspector — topology + per-run trace for the compiled LangGraphs.
# Read-only; does not invoke any graph.
app.include_router(graphs_router)

# Static UI
WEB_DIR = pathlib.Path(__file__).parent.parent.parent.parent / "web"
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/")
    def root():
        return FileResponse(str(WEB_DIR / "index.html"))


# ── Module-level evaluator (warm + reloadable) ───────────────────────────

_features = FeatureCache()
_rules = load_rules(statuses=("active", "shadow"))
_evaluator = Evaluator(rules=_rules, features=_features)


def _reload_rules() -> int:
    global _rules, _evaluator
    _rules = load_rules(statuses=("active", "shadow"))
    _evaluator = Evaluator(rules=_rules, features=_features)
    return len(_rules)


# ── Request models ──────────────────────────────────────────────────────

class AuthoriseReq(BaseModel):
    bet_id: UUID = Field(default_factory=uuid4)
    stake: Decimal
    currency: str = "USD"
    funding_source: str = "credit"
    market: str | None = None

class SettleReq(BaseModel):
    bet_id: UUID
    outcome: str  # 'won' | 'lost' | 'void' | 'cashout'
    payout: Decimal | None = None

class CancelReq(BaseModel):
    bet_id: UUID

class RevokeReq(BaseModel):
    reason: str = "operator-initiated"


def _principal(binding_id: str, token: str | None):
    if not token:
        raise HTTPException(401, "missing X-Binding-Token")
    try:
        return authenticate(binding_id, token)
    except ValueError as e:
        raise HTTPException(401, str(e)) from e


def _facility_for(person_id: UUID) -> dict:
    with cursor() as cur:
        cur.execute(
            "SELECT facility_id, current_limit, available_credit, "
            "       outstanding_balance, utilisation_pct, affordability_score, status "
            "FROM credit.facility WHERE person_id = %s "
            "AND status NOT IN ('closed') ORDER BY originated_at DESC LIMIT 1",
            (str(person_id),),
        )
        return dict(cur.fetchone() or {})


# ── Routes ──────────────────────────────────────────────────────────────

@app.get("/healthz")
def health():
    return {
        "status": "ok",
        "rules_loaded": len(_rules),
        "active_rules": sum(1 for r in _rules if r.status == "active"),
        "shadow_rules": sum(1 for r in _rules if r.status == "shadow"),
    }


@app.post("/v1/wallets/{binding_id}/authorise")
def authorise(
    req: AuthoriseReq,
    binding_id: str = Path(...),
    x_binding_token: str | None = Header(default=None),
):
    p = _principal(binding_id, x_binding_token)
    if "authorise_bet" not in p.scopes:
        raise HTTPException(403, "scope missing: authorise_bet")

    facility = _facility_for(p.person_id)
    if not facility:
        raise HTTPException(409, "no active credit facility")

    if facility["status"] == "frozen":
        return {"decision": "DECLINE", "reason_code": "FACILITY_FROZEN"}

    decision = _evaluator.decide(
        person_id=str(p.person_id),
        facility=facility,
        event_ctx={"drawdown": {"amount": float(req.stake)}},
        jurisdiction=DEFAULT_JURISDICTION,
    )

    # Tier-1/2 hard limit hit → decline
    if decision.winning and decision.winning.effect in ("block_drawdown", "revoke", "freeze"):
        commit_result = _evaluator.commit(
            decision, facility_id=facility["facility_id"],
            actor_id=f"binding:{binding_id}",
        )
        return {
            "decision": "DECLINE",
            "reason_code": decision.winning.reason_code,
            "rule_id": decision.winning.rule_id,
            "audit_sequence_no": commit_result.get("audit_sequence_no"),
        }

    # Soft signals (alert / require_review / decrease) — record + still authorise.
    # NOTE: the response string is `DECLINE_WITH_REASON` per VM brief §3 (Decision
    # response contract: AUTHORISE | DECLINE | DECLINE_WITH_REASON). The action
    # IS still an authorise on this branch (the bet clears), but the spec's
    # third-state wording is DECLINE_WITH_REASON because it conveys 'there is
    # a reason attached that the operator must surface'. See ADR-016. We
    # preserve the `soft_effect` field so the operator can distinguish a
    # soft-signal authorise (this branch) from a hard decline (the branch above).
    if decision.winning and decision.winning.effect in ("alert", "require_review", "decrease"):
        commit_result = _evaluator.commit(
            decision, facility_id=facility["facility_id"],
            actor_id=f"binding:{binding_id}",
        )
        return {
            "decision": "DECLINE_WITH_REASON",
            "reason_code": decision.winning.reason_code,
            "rule_id": decision.winning.rule_id,
            "soft_effect": decision.winning.effect,
            "audit_sequence_no": commit_result.get("audit_sequence_no"),
        }

    # Authorise: write the drawdown row + audit event
    drawdown_id = uuid4()
    with cursor() as cur:
        cur.execute(
            "INSERT INTO credit.drawdown (drawdown_id, facility_id, amount, "
            "operator_id, bet_id, drawn_at) "
            "VALUES (%s, %s, %s, %s, %s, now())",
            (str(drawdown_id), str(facility["facility_id"]),
             float(req.stake), str(p.operator_id), str(req.bet_id)),
        )
    audit = append_event(
        actor_type="operator", actor_id=str(p.operator_id),
        action="DRAWDOWN_AUTHORISED",
        resource_type="credit.drawdown", resource_id=drawdown_id,
        payload={"bet_id": str(req.bet_id), "amount": str(req.stake),
                 "binding_id": binding_id},
    )
    return {
        "decision": "AUTHORISE",
        "drawdown_id": str(drawdown_id),
        "bet_id": str(req.bet_id),
        "audit_sequence_no": audit["sequence_no"],
    }


@app.post("/v1/wallets/{binding_id}/settle")
def settle(
    req: SettleReq,
    binding_id: str = Path(...),
    x_binding_token: str | None = Header(default=None),
):
    p = _principal(binding_id, x_binding_token)
    if "settle" not in p.scopes:
        raise HTTPException(403, "scope missing: settle")
    with cursor() as cur:
        cur.execute(
            "UPDATE activity.bet SET status = %s, settled_at = now() "
            "WHERE bet_id = %s AND person_id = %s "
            "RETURNING bet_id",
            (req.outcome, str(req.bet_id), str(p.person_id)),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "bet not found")
    audit = append_event(
        actor_type="operator", actor_id=str(p.operator_id),
        action="BET_SETTLED",
        resource_type="activity.bet", resource_id=req.bet_id,
        payload={"outcome": req.outcome, "payout": str(req.payout) if req.payout else None},
    )
    return {"settled": True, "bet_id": str(req.bet_id),
            "audit_sequence_no": audit["sequence_no"]}


@app.post("/v1/wallets/{binding_id}/cancel")
def cancel(
    req: CancelReq,
    binding_id: str = Path(...),
    x_binding_token: str | None = Header(default=None),
):
    p = _principal(binding_id, x_binding_token)
    with cursor() as cur:
        cur.execute(
            "UPDATE activity.bet SET status = 'void', settled_at = now() "
            "WHERE bet_id = %s AND person_id = %s",
            (str(req.bet_id), str(p.person_id)),
        )
    audit = append_event(
        actor_type="operator", actor_id=str(p.operator_id),
        action="BET_CANCELLED",
        resource_type="activity.bet", resource_id=req.bet_id,
        payload={"binding_id": binding_id},
    )
    return {"cancelled": True, "audit_sequence_no": audit["sequence_no"]}


@app.get("/v1/wallets/{binding_id}/balance")
def balance(
    binding_id: str = Path(...),
    x_binding_token: str | None = Header(default=None),
):
    p = _principal(binding_id, x_binding_token)
    with cursor() as cur:
        cur.execute(
            "SELECT coalesce(sum(available_balance), 0) AS cash "
            "FROM wallet.account WHERE person_id = %s AND status = 'active'",
            (str(p.person_id),),
        )
        cash = cur.fetchone()["cash"]
    facility = _facility_for(p.person_id)
    return {
        "binding_id": binding_id,
        "person_id": str(p.person_id),
        "cash_available": str(cash),
        "credit_available": str(facility.get("available_credit", 0)),
        "credit_limit": str(facility.get("current_limit", 0)),
        "facility_status": facility.get("status"),
    }


@app.post("/v1/wallets/{binding_id}/revoke")
def revoke(
    req: RevokeReq,
    binding_id: str = Path(...),
    x_binding_token: str | None = Header(default=None),
):
    p = _principal(binding_id, x_binding_token)
    revoke_binding(binding_id, reason=req.reason)
    audit = append_event(
        actor_type="operator", actor_id=str(p.operator_id),
        action="BINDING_REVOKED",
        resource_type="platform.binding", resource_id=p.binding_id,
        payload={"reason": req.reason},
    )
    return {"revoked": True, "audit_sequence_no": audit["sequence_no"]}


@app.post("/v1/admin/rules/reload")
def reload_rules():
    n = _reload_rules()
    return {"rules_loaded": n}
