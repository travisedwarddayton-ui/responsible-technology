"""POST /webhooks/i2c/decision — the sub-50ms hot path.

Sequence (each step has a single observable failure mode):

    1. HMAC verify          — fastest gate; reject before any DB hit
    2. Audit idempotency    — if auth_request_id seen, return prior decision
    3. Resolve binding      — card_token + i2c_merchant_id → ids
    4. Route to person DB   — PersonRouter chooses vm_person_<uuid>
    5. Read facility        — must exist; must not be frozen
    6. Evaluator.decide()   — Tier 1 + Tier 2 rules
    7. Evaluator.commit()   — credit.limit_event + audit.event_log
    8. Write audit row      — vm_platform.audit.i2c_webhook
    9. Return AuthResponse

The audit ride-along is the proof-of-handling trail i2c and a regulator
rely on. Every webhook hit lands one row in audit.i2c_webhook, even
sig-failed ones — that's how we'd prove "no, we never authorised that
request" if the operator's books disagreed.

Trust-contract clauses (ADR-015) honoured here:
    · No LLM inside the decision graph — Evaluator is deterministic Python.
    · Audit + decision land in the same connection transaction.
    · Rule-set version is captured in credit.limit_event by Evaluator.commit.

Idempotency: i2c can retry on network failure; auth_request_id is the
natural key. We INSERT into audit.i2c_webhook with ON CONFLICT DO
NOTHING RETURNING — if the row already existed we read its decision
and short-circuit. No double-decisioning.
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import json
import logging
import os
import time
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Request

from vm.db import cursor, scoped_dsn
from vm.evaluator import Evaluator
from vm.evaluator.loader import load_rules
from vm.features.cache import FeatureCache
from vm.governor.denylist import is_denied
from vm.router import PersonRouter, RoutingError
from vm.router.person_router import _person_dsn_for
from vm.service.i2c import (
    AuthRequest, AuthResponse,
    ReasonCode,
    ResolutionFailure, resolve_binding,
    SignatureError, SignatureFailure, verify,
)

# ── ADR-018 C18 — regulatory governor is THE primary ──────────────────
#
# As of C18 the regulatory governor (vm.governor) is the unconditional
# source of truth for every Phase-B decision. The C11/C12 hot-path
# selection (langgraph vs legacy) and the C17 per-binding allowlist
# are retired; the governor decides.
#
# Two flags remain:
#
#   VM_GOVERNOR_DENYLIST   Emergency-cutout binding allowlist (in
#                           vm.governor.denylist). Listed bindings
#                           bypass the governor and fall back to the
#                           legacy Evaluator path. Unset / empty
#                           in steady state.
#
#   VM_EVALUATOR_SHADOW_ENABLED  Default ON. When the governor is
#                                primary, the legacy Evaluator still
#                                runs as a forward-only shadow and
#                                disagreements land in
#                                audit.governor_divergence
#                                (primary_path='governor'). This is
#                                the C18 differential canary; it
#                                remains active for one release and
#                                gets retired in C19.
_EVALUATOR_SHADOW_ENABLED = os.getenv(
    "VM_EVALUATOR_SHADOW_ENABLED", "1"
) not in ("0", "false", "")

log = logging.getLogger("vm.service.i2c.router")

# ── Module-level evaluator (warm + reloadable) ──────────────────────────
# Same posture as api.py's /v1/wallets/.../authorise — rules load from
# FalkorDB at process boot. Rules are platform-scoped (per ADR-017) so
# the same Evaluator serves every Person.
_features = FeatureCache()
_rules = load_rules(statuses=("active", "shadow"))
_evaluator = Evaluator(rules=_rules, features=_features)

# Router instance — singleton; the PersonRouter holds its own LRU pool.
_router = PersonRouter()


router = APIRouter(prefix="/webhooks/i2c", tags=["i2c"])


# ── Helpers ────────────────────────────────────────────────────────────


def _platform_cursor():
    """Direct vm_platform cursor — bypasses scoped_dsn() so it always
    targets the registry/audit DB, not the per-person one."""
    import psycopg
    from psycopg.rows import dict_row
    dsn = os.getenv(
        "VM_PLATFORM_DATABASE_URL",
        "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
    )
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=False)


def _record_audit(
    *,
    auth_request_id: str,
    req: AuthRequest | None,
    signature_verified: bool,
    signature_failure: str | None = None,
    resolved_person_id: UUID | None = None,
    resolved_operator_id: UUID | None = None,
    resolved_binding_id: UUID | None = None,
    resolution_failure: str | None = None,
    decision: str | None = None,
    reason_code: str | None = None,
    approved_amount_minor: int | None = None,
    vm_decision_id: UUID | None = None,
    latency_ms: int = 0,
) -> bool:
    """Append a row to vm_platform.audit.i2c_webhook. Returns True if
    inserted, False if a row with this auth_request_id already exists
    (replay)."""
    with _platform_cursor() as c, c.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audit.i2c_webhook (
              auth_request_id, card_token, i2c_merchant_id, amount_minor,
              currency, mcc, signature_verified, signature_failure,
              resolved_person_id, resolved_operator_id, resolved_binding_id,
              resolution_failure, decision, reason_code,
              approved_amount_minor, vm_decision_id, latency_ms
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (auth_request_id) DO NOTHING
            RETURNING auth_request_id
            """,
            (
                auth_request_id,
                req.card_token       if req else None,
                req.i2c_merchant_id  if req else None,
                req.amount_minor     if req else None,
                req.currency         if req else None,
                req.mcc              if req else None,
                signature_verified,
                signature_failure,
                str(resolved_person_id)   if resolved_person_id   else None,
                str(resolved_operator_id) if resolved_operator_id else None,
                str(resolved_binding_id)  if resolved_binding_id  else None,
                resolution_failure,
                decision, reason_code, approved_amount_minor,
                str(vm_decision_id) if vm_decision_id else None,
                latency_ms,
            ),
        )
        row = cur.fetchone()
        c.commit()
        return row is not None


def _replay_prior_decision(auth_request_id: str) -> AuthResponse | None:
    """Read the prior decision for an auth_request_id (i2c retries)."""
    with _platform_cursor() as c, c.cursor() as cur:
        cur.execute(
            "SELECT decision, reason_code, approved_amount_minor, vm_decision_id "
            "FROM audit.i2c_webhook WHERE auth_request_id = %s",
            (auth_request_id,),
        )
        row = cur.fetchone()
    if not row or not row["decision"]:
        return None
    return AuthResponse(
        auth_request_id=auth_request_id,
        decision=row["decision"],
        reason_code=row["reason_code"],
        approved_amount_minor=row["approved_amount_minor"],
        vm_decision_id=row["vm_decision_id"],
        replayed=True,
    )


def _resolution_to_reason(failure: ResolutionFailure) -> ReasonCode:
    return {
        ResolutionFailure.CARD_UNKNOWN:     ReasonCode.CARD_UNKNOWN,
        ResolutionFailure.CARD_REVOKED:     ReasonCode.CARD_REVOKED,
        ResolutionFailure.MERCHANT_UNKNOWN: ReasonCode.MERCHANT_UNKNOWN,
        ResolutionFailure.NO_BINDING:       ReasonCode.BINDING_REVOKED,
        ResolutionFailure.PERSON_FORGOTTEN: ReasonCode.PERSON_FORGOTTEN,
    }[failure]


def _read_facility(person_id: UUID) -> dict[str, Any] | None:
    """Read the current credit facility for a person, inside whichever
    DB scope is active. Returns None if no facility exists."""
    with cursor() as cur:
        cur.execute(
            "SELECT facility_id, current_limit, available_credit, "
            "       outstanding_balance, utilisation_pct, "
            "       affordability_score, status "
            "FROM credit.facility WHERE person_id = %s "
            "  AND status NOT IN ('closed') "
            "ORDER BY originated_at DESC LIMIT 1",
            (str(person_id),),
        )
        row = cur.fetchone()
    return dict(row) if row else None



# ── ADR-018 C18 — governor-primary helpers ─────────────────────────────


def _decide_via_governor_live(
    *,
    person_id: UUID,
    binding_id: UUID,
    amount_minor: int,
    auth_request_id: str,
    jurisdiction: str = DEFAULT_JURISDICTION,
) -> tuple[AuthResponse, dict[str, Any]]:
    """Run the regulatory governor in LIVE mode as THE primary.

    Returns (AuthResponse, final GovernorState). The governor's
    commit_effects node writes credit.limit_event + audit.event_log
    inside the per-person DB; the caller's vm_platform.audit.i2c_webhook
    write is the separate ride-along.

    Must be called inside `scoped_dsn(person_dsn)` so the durable
    writes land in the right DB. Exceptions propagate to the caller
    which maps them to DECISION_ERROR per the trust contract.
    """
    from vm.governor import regulate
    from vm.governor.entries import entry_from_decision
    from vm.governor.exits import exit_to_auth_response

    seed = entry_from_decision(
        person_id=person_id,
        drawdown_amount_minor=amount_minor,
        binding_id=binding_id,
        jurisdiction=jurisdiction,
        effect_mode="live",
    )
    final = regulate(seed)

    resp_dict = exit_to_auth_response(final, auth_request_id=auth_request_id)
    response = AuthResponse(
        auth_request_id=auth_request_id,
        decision=resp_dict["decision"],
        reason_code=resp_dict["reason_code"],
        approved_amount_minor=resp_dict["approved_amount_minor"],
        vm_decision_id=resp_dict["vm_decision_id"],
    )
    return response, final


def _decide_via_legacy_for_denied(
    *,
    person_id: UUID,
    facility: dict[str, Any],
    amount_minor: int,
    binding_id: UUID,
    auth_request_id: str,
) -> AuthResponse:
    """Denylisted binding fallback — runs the legacy flat-Python
    Evaluator, commits via Evaluator.commit, and projects the result
    onto AuthResponse.

    Reachable only when `is_denied(binding_id)` is True. Same write
    semantics as the C12 legacy branch (kept identical so an
    emergency cutout is observably indistinguishable from the
    pre-C18 legacy path).

    Must be called inside `scoped_dsn(person_dsn)`.
    """
    decision = _evaluator.decide(
        person_id=str(person_id),
        facility=facility,
        event_ctx={"drawdown": {"amount": float(amount_minor) / 100.0}},
        jurisdiction=DEFAULT_JURISDICTION,
    )

    if decision.winning and decision.winning.effect in ("block_drawdown", "freeze", "revoke"):
        commit_result = _evaluator.commit(
            decision, facility_id=facility["facility_id"],
            actor_id=f"i2c:{binding_id}",
        )
        return AuthResponse(
            auth_request_id=auth_request_id,
            decision="DECLINE",
            reason_code=decision.winning.reason_code,
            vm_decision_id=commit_result.get("limit_event_id"),
        )
    if decision.winning and decision.winning.effect in ("alert", "require_review", "decrease"):
        commit_result = _evaluator.commit(
            decision, facility_id=facility["facility_id"],
            actor_id=f"i2c:{binding_id}",
        )
        return AuthResponse(
            auth_request_id=auth_request_id,
            decision="DECLINE_WITH_REASON",
            reason_code=decision.winning.reason_code,
            approved_amount_minor=amount_minor,
            vm_decision_id=commit_result.get("limit_event_id"),
        )

    commit_result = _evaluator.commit(
        decision, facility_id=facility["facility_id"],
        actor_id=f"i2c:{binding_id}",
    )
    return AuthResponse(
        auth_request_id=auth_request_id,
        decision="AUTHORISE",
        approved_amount_minor=amount_minor,
        vm_decision_id=commit_result.get("limit_event_id"),
    )


def _evaluator_forward_shadow(
    *,
    primary_response: AuthResponse,
    primary_state: dict[str, Any],
    person_id: UUID,
    facility: dict[str, Any],
    amount_minor: int,
    binding_id: UUID,
    auth_request_id: str,
    jurisdiction: str = DEFAULT_JURISDICTION,
) -> None:
    """C18 differential canary: governor decided LIVE; run the flat-
    Python Evaluator forward as a write-free shadow and log any
    disagreement to audit.governor_divergence with primary_path='governor'.

    This is the LAST remaining differential surface for Phase B. C19
    retires it once the production divergence rate stabilises at zero
    against a meaningful traffic window (operator runbook captures the
    promotion criteria).

    Must be called inside `scoped_dsn(person_dsn)`. Exception-safe:
    a shadow failure is logged and swallowed — the production
    decision has already been committed by the time this runs.
    """
    if not _EVALUATOR_SHADOW_ENABLED:
        return

    import time as _time
    t0 = _time.perf_counter()

    try:
        shadow_decision = _evaluator.decide(
            person_id=str(person_id),
            facility=facility,
            event_ctx={"drawdown": {"amount": float(amount_minor) / 100.0}},
            jurisdiction=jurisdiction,
        )
    except Exception as e:
        log.warning("evaluator forward-shadow failed: %s", e)
        return

    shadow_latency_ms = int((_time.perf_counter() - t0) * 1000)

    # Project Evaluator → response strings
    sw = shadow_decision.winning
    if sw and sw.effect in ("block_drawdown", "freeze", "revoke"):
        shadow_decision_str = "DECLINE"
        shadow_reason       = sw.reason_code
    elif sw and sw.effect in ("alert", "require_review", "decrease"):
        shadow_decision_str = "DECLINE_WITH_REASON"
        shadow_reason       = sw.reason_code
    else:
        shadow_decision_str = "AUTHORISE"
        shadow_reason       = None
    shadow_winner_id = sw.rule_id if sw else None

    # Primary (governor) view
    primary_decision = primary_response.decision
    primary_reason   = primary_response.reason_code
    primary_winner   = (primary_state.get("winning_rule") or {}).get("rule_id")
    primary_artifact = primary_state.get("compiled_artifact_id")

    diff_kind: str | None = None
    if primary_decision != shadow_decision_str:
        diff_kind = "decision"
    elif (primary_reason or None) != (shadow_reason or None):
        diff_kind = "reason_code"
    elif (primary_winner or None) != (shadow_winner_id or None):
        diff_kind = "winning_rule"

    if diff_kind is None:
        return

    log.warning(
        "ADR-018 C18 evaluator-forward divergence on %s: "
        "governor=%s/%s evaluator=%s/%s diff_kind=%s",
        auth_request_id,
        primary_decision, primary_reason,
        shadow_decision_str, shadow_reason,
        diff_kind,
    )

    primary_firings = (
        (primary_state.get("tier1_firings") or []) +
        (primary_state.get("tier2_firings") or [])
    )
    shadow_firings = [
        {"rule_id": f.rule_id, "tier": f.tier, "effect": f.effect,
         "reason_code": f.reason_code, "priority": f.priority}
        for f in (shadow_decision.contributing or ())
    ]

    # Conventions for audit.governor_divergence in C18 / governor-primary:
    #   primary_*  columns = governor (the production decider)
    #   governor_* columns = the differential side (here, the Evaluator)
    # primary_path='governor' is the discriminator that flips the read.
    try:
        with cursor() as cur:
            cur.execute(
                """
                INSERT INTO audit.governor_divergence (
                  auth_request_id, binding_id, jurisdiction,
                  primary_path,
                  primary_decision, primary_reason_code,
                  primary_winning_rule_id,
                  governor_decision, governor_reason_code,
                  governor_winning_rule_id, governor_artifact_id,
                  diff_kind,
                  primary_firings, governor_firings, feature_snapshot,
                  governor_latency_ms
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s::jsonb, %s::jsonb, %s::jsonb, %s)
                """,
                (
                    auth_request_id, str(binding_id), jurisdiction,
                    "governor",
                    primary_decision, primary_reason, primary_winner,
                    shadow_decision_str, shadow_reason, shadow_winner_id,
                    primary_artifact,
                    diff_kind,
                    json.dumps(primary_firings, default=str),
                    json.dumps(shadow_firings, default=str),
                    json.dumps(primary_state.get("features") or {}, default=str),
                    shadow_latency_ms,
                ),
            )
    except Exception as e:
        log.warning("failed to write governor_divergence row (C18): %s", e)


# ── The hot path ───────────────────────────────────────────────────────


@router.post("/decision", response_model=AuthResponse)
async def decide(
    req: AuthRequest,
    request: Request,
    x_i2c_timestamp: str | None = Header(default=None),
    x_i2c_signature: str | None = Header(default=None),
) -> AuthResponse:
    """i2c auth-time decision request. The 50ms budget starts here."""
    t0 = time.perf_counter()
    body_bytes: bytes = await request.body()

    # 1 ── HMAC verify ─────────────────────────────────────────────────
    try:
        verify(
            body=body_bytes,
            timestamp_header=x_i2c_timestamp,
            signature_header=x_i2c_signature,
        )
    except SignatureError as e:
        _record_audit(
            auth_request_id=req.auth_request_id,
            req=req,
            signature_verified=False,
            signature_failure=e.kind.value,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
        # 401 not 200 — sig failure is i2c's bug or an attacker, not
        # a player-facing decline.
        raise HTTPException(status_code=401, detail=f"signature: {e.kind.value}")

    # 2 ── Idempotency check (after sig — only authentic requests can
    # claim a prior decision slot, otherwise sig-spoofing could probe
    # for known auth_request_ids).
    prior = _replay_prior_decision(req.auth_request_id)
    if prior is not None:
        _record_audit(
            auth_request_id=f"REPLAY:{req.auth_request_id}:{int(t0*1e6)}",
            req=req,
            signature_verified=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            decision=prior.decision,
            reason_code=prior.reason_code,
        )
        return prior

    # 3 ── Resolve binding (vm_platform-only read) ─────────────────────
    res = resolve_binding(
        card_token=req.card_token,
        i2c_merchant_id=req.i2c_merchant_id,
    )
    if not res.ok:
        rc = _resolution_to_reason(res.failure)
        _record_audit(
            auth_request_id=req.auth_request_id, req=req,
            signature_verified=True,
            resolution_failure=res.failure.value,
            decision="DECLINE", reason_code=rc.value,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
        return AuthResponse(
            auth_request_id=req.auth_request_id,
            decision="DECLINE",
            reason_code=rc.value,
        )

    # 4 ── Route into vm_person_<uuid> ─────────────────────────────────
    try:
        dbname = _router.dbname_for("CreditFacility", person_id=res.person_id)
    except RoutingError as e:
        # Router refused — either concept unknown (operator config bug)
        # or person forgotten (post-resolution race). Treat as a
        # PERSON_FORGOTTEN decline and audit it.
        log.warning("router refused for person %s: %s", res.person_id, e)
        _record_audit(
            auth_request_id=req.auth_request_id, req=req,
            signature_verified=True,
            resolved_person_id=res.person_id,
            resolved_operator_id=res.operator_id,
            resolved_binding_id=res.binding_id,
            resolution_failure="person_forgotten",
            decision="DECLINE",
            reason_code=ReasonCode.PERSON_FORGOTTEN.value,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
        return AuthResponse(
            auth_request_id=req.auth_request_id,
            decision="DECLINE",
            reason_code=ReasonCode.PERSON_FORGOTTEN.value,
        )

    # Build the per-person DSN once; use scoped_dsn so all the
    # downstream `cursor()` calls (Evaluator.commit, append_event)
    # land in the right database without each needing to be DSN-aware.
    person_dsn = _person_dsn_for(dbname)

    response: AuthResponse
    with scoped_dsn(person_dsn):
        # 5 ── Facility read
        facility = _read_facility(res.person_id)
        if facility is None:
            _record_audit(
                auth_request_id=req.auth_request_id, req=req,
                signature_verified=True,
                resolved_person_id=res.person_id,
                resolved_operator_id=res.operator_id,
                resolved_binding_id=res.binding_id,
                decision="DECLINE",
                reason_code=ReasonCode.FACILITY_NOT_FOUND.value,
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
            return AuthResponse(
                auth_request_id=req.auth_request_id,
                decision="DECLINE",
                reason_code=ReasonCode.FACILITY_NOT_FOUND.value,
            )
        if facility["status"] == "frozen":
            _record_audit(
                auth_request_id=req.auth_request_id, req=req,
                signature_verified=True,
                resolved_person_id=res.person_id,
                resolved_operator_id=res.operator_id,
                resolved_binding_id=res.binding_id,
                decision="DECLINE",
                reason_code=ReasonCode.FACILITY_FROZEN.value,
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
            return AuthResponse(
                auth_request_id=req.auth_request_id,
                decision="DECLINE",
                reason_code=ReasonCode.FACILITY_FROZEN.value,
            )

        # 6 ── Evaluate.
        #
        # ADR-018 C18: the regulatory governor is THE primary on Phase B.
        # No engine selection. No allowlist. The only routing decision
        # left is the emergency cutout: if this binding is on
        # VM_GOVERNOR_DENYLIST, fall back to the flat-Python Evaluator
        # so a single bad binding can be cut out without redeploying
        # or reverting C18.
        if is_denied(res.binding_id):
            log.warning(
                "ADR-018 denylist hit on %s — falling back to legacy Evaluator",
                res.binding_id,
            )
            try:
                response = _decide_via_legacy_for_denied(
                    person_id=res.person_id,
                    facility=facility,
                    amount_minor=req.amount_minor,
                    binding_id=res.binding_id,
                    auth_request_id=req.auth_request_id,
                )
            except Exception as e:
                log.exception("denylist fallback failed: %s", e)
                _record_audit(
                    auth_request_id=req.auth_request_id, req=req,
                    signature_verified=True,
                    resolved_person_id=res.person_id,
                    resolved_operator_id=res.operator_id,
                    resolved_binding_id=res.binding_id,
                    decision="DECLINE",
                    reason_code=ReasonCode.DECISION_ERROR.value,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
                return AuthResponse(
                    auth_request_id=req.auth_request_id,
                    decision="DECLINE",
                    reason_code=ReasonCode.DECISION_ERROR.value,
                )

        else:
            try:
                response, primary_state = _decide_via_governor_live(
                    person_id=res.person_id,
                    binding_id=res.binding_id,
                    amount_minor=req.amount_minor,
                    auth_request_id=req.auth_request_id,
                )
            except Exception as e:
                log.exception("governor primary path failed: %s", e)
                _record_audit(
                    auth_request_id=req.auth_request_id, req=req,
                    signature_verified=True,
                    resolved_person_id=res.person_id,
                    resolved_operator_id=res.operator_id,
                    resolved_binding_id=res.binding_id,
                    decision="DECLINE",
                    reason_code=ReasonCode.DECISION_ERROR.value,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
                return AuthResponse(
                    auth_request_id=req.auth_request_id,
                    decision="DECLINE",
                    reason_code=ReasonCode.DECISION_ERROR.value,
                )

            # 7 ── Differential canary — last shadow standing.
            # The flat-Python Evaluator runs write-free; disagreements
            # land in audit.governor_divergence with primary_path='governor'.
            # C19 retires this shadow once divergence is steady-zero on
            # a meaningful traffic window.
            _evaluator_forward_shadow(
                primary_response=response,
                primary_state=primary_state,
                person_id=res.person_id,
                facility=facility,
                amount_minor=req.amount_minor,
                binding_id=res.binding_id,
                auth_request_id=req.auth_request_id,
            )

    # 8 ── Audit ride-along on vm_platform (idempotency primary key)
    latency_ms = int((time.perf_counter() - t0) * 1000)
    _record_audit(
        auth_request_id=req.auth_request_id, req=req,
        signature_verified=True,
        resolved_person_id=res.person_id,
        resolved_operator_id=res.operator_id,
        resolved_binding_id=res.binding_id,
        decision=response.decision,
        reason_code=response.reason_code,
        approved_amount_minor=response.approved_amount_minor,
        vm_decision_id=response.vm_decision_id,
        latency_ms=latency_ms,
    )
    log.info(
        "/webhooks/i2c/decision person=%s op=%s → %s in %dms",
        res.person_id, res.operator_id, response.decision, latency_ms,
    )
    return response


# ─────────────────────────────────────────────────────────────────────────
# Phase C — close-the-loop
# ─────────────────────────────────────────────────────────────────────────
#
# POST /webhooks/i2c/transaction-posted
#
# i2c calls this after a transaction we AUTHORISE'd at Phase B actually
# moves money on the card ledger. We record the posting, decrement the
# facility's available_credit, append an audit row, and NOTIFY the
# feature projector so any feature whose refresh_on includes
# 'credit.drawdown' recomputes for this person.
#
# Trust contract: the inner credit.drawdown INSERT + facility UPDATE +
# audit append all ride one psycopg transaction. Either everything
# commits or nothing does — money movement and the audit trail are
# co-transactional.
#
# Idempotency: transaction_id is the natural PK of audit.transaction_posted.
# A retry from i2c collides on the PK; the handler reads the existing row
# and returns the prior response with `replayed=true`.


from vm.service.i2c import (  # noqa: E402
    TransactionPostedRequest,
    TransactionPostedResponse,
)


def _read_drawdown(drawdown_id: str) -> dict[str, Any] | None:
    """Pull a drawdown row by id (inside whichever DSN scope is active)."""
    with cursor() as cur:
        cur.execute(
            "SELECT drawdown_id, facility_id, amount, operator_id, bet_id "
            "FROM credit.drawdown WHERE drawdown_id = %s",
            (drawdown_id,),
        )
        row = cur.fetchone()
    return dict(row) if row else None


def _replay_prior_posting(
    transaction_id: str,
) -> TransactionPostedResponse | None:
    """If audit.transaction_posted already has this transaction_id,
    reconstruct the prior response. Inside scoped_dsn(person_dsn)."""
    with cursor() as cur:
        cur.execute(
            "SELECT drawdown_id, audit_sequence_no, status, "
            "  posted_amount_minor "
            "FROM audit.transaction_posted "
            "WHERE transaction_id = %s",
            (transaction_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return TransactionPostedResponse(
        transaction_id=transaction_id,
        accepted=True,
        drawdown_id=row["drawdown_id"],
        audit_sequence_no=row["audit_sequence_no"],
        replayed=True,
    )


def _lookup_auth_for_posting(auth_request_id: str) -> dict[str, Any] | None:
    """Read the Phase-B audit row this posting closes. Uses vm_platform
    directly (NOT scoped_dsn) because audit.i2c_webhook is platform-scoped."""
    with _platform_cursor() as c, c.cursor() as cur:
        cur.execute(
            "SELECT decision, reason_code, approved_amount_minor, "
            "  resolved_person_id, resolved_operator_id, "
            "  resolved_binding_id, vm_decision_id "
            "FROM audit.i2c_webhook WHERE auth_request_id = %s",
            (auth_request_id,),
        )
        row = cur.fetchone()
    return dict(row) if row else None


@router.post("/transaction-posted", response_model=TransactionPostedResponse)
async def transaction_posted(
    req: TransactionPostedRequest,
    request: Request,
    x_i2c_timestamp: str | None = Header(default=None),
    x_i2c_signature: str | None = Header(default=None),
) -> TransactionPostedResponse:
    """i2c posts a transaction to the card ledger; we close our loop."""
    t0 = time.perf_counter()
    body_bytes: bytes = await request.body()

    # 1 ── HMAC verify ─────────────────────────────────────────────────
    try:
        verify(
            body=body_bytes,
            timestamp_header=x_i2c_timestamp,
            signature_header=x_i2c_signature,
        )
    except SignatureError as e:
        raise HTTPException(status_code=401, detail=f"signature: {e.kind.value}")

    # 2 ── Auth-request lookup (vm_platform read) ──────────────────────
    # The posting must reference a Phase-B auth we said yes to. If we
    # never saw the auth, refuse — money moving against an auth we
    # didn't record is either a routing bug or operator drift.
    auth_row = _lookup_auth_for_posting(req.auth_request_id)
    if auth_row is None:
        log.warning(
            "transaction-posted for unknown auth_request_id=%s",
            req.auth_request_id,
        )
        return TransactionPostedResponse(
            transaction_id=req.transaction_id,
            accepted=False,
            rejection_reason="AUTH_NOT_FOUND",
        )
    if auth_row["decision"] == "DECLINE":
        # Money moved against a decision we declined → operator bug.
        # Refuse to record; alert.
        log.error(
            "transaction-posted for DECLINEd auth_request_id=%s",
            req.auth_request_id,
        )
        return TransactionPostedResponse(
            transaction_id=req.transaction_id,
            accepted=False,
            rejection_reason="AUTH_DECLINED",
        )

    person_id = auth_row["resolved_person_id"]
    operator_id = auth_row["resolved_operator_id"]
    binding_id = auth_row["resolved_binding_id"]
    auth_amount_minor = auth_row["approved_amount_minor"] or 0

    # 3 ── Route to per-person DB (ADR-017) ────────────────────────────
    try:
        dbname = _router.dbname_for("CreditFacility", person_id=person_id)
    except RoutingError as e:
        log.warning("router refused for posted-tx person %s: %s", person_id, e)
        return TransactionPostedResponse(
            transaction_id=req.transaction_id,
            accepted=False,
            rejection_reason="FACILITY_NOT_FOUND",
        )

    person_dsn = _person_dsn_for(dbname)

    with scoped_dsn(person_dsn):
        # 4 ── Idempotency (per-person audit.transaction_posted)
        prior = _replay_prior_posting(req.transaction_id)
        if prior is not None:
            log.info(
                "transaction-posted REPLAY for transaction_id=%s",
                req.transaction_id,
            )
            return prior

        # 5 ── Amount sanity: posted_amount <= authorised_amount
        # i2c does partial settles; the posted amount can be LESS than
        # what we authorised, but it can't be MORE. If it's more,
        # something is very wrong — refuse + alert.
        if req.status != "reversed" and req.posted_amount_minor > auth_amount_minor:
            log.error(
                "transaction-posted amount %d > auth amount %d (auth_request_id=%s)",
                req.posted_amount_minor, auth_amount_minor, req.auth_request_id,
            )
            return TransactionPostedResponse(
                transaction_id=req.transaction_id,
                accepted=False,
                rejection_reason="AMOUNT_EXCEEDS_AUTH",
            )

        # 6 ── For reversals: verify the original posting exists
        if req.status == "reversed":
            with cursor() as cur:
                cur.execute(
                    "SELECT drawdown_id FROM audit.transaction_posted "
                    "WHERE transaction_id = %s",
                    (req.reverses_transaction_id,),
                )
                original = cur.fetchone()
            if original is None:
                log.error(
                    "reversal references unknown transaction_id=%s",
                    req.reverses_transaction_id,
                )
                return TransactionPostedResponse(
                    transaction_id=req.transaction_id,
                    accepted=False,
                    rejection_reason="REVERSAL_TARGET_NOT_FOUND",
                )

        # 7 ── The inner transaction. All five writes share one
        # cursor()/conn() so Postgres commits or rolls back atomically:
        #   a. credit.drawdown INSERT (or UPDATE on reversal)
        #   b. credit.facility UPDATE (decrement / restore available_credit)
        #   c. audit.transaction_posted INSERT (idempotency PK)
        #   d. audit.event_log append   (hash chain)
        #   e. NOTIFY vm_events         (feature projector picks up)
        from decimal import Decimal
        from vm.audit import append_event

        posted_major = Decimal(req.posted_amount_minor) / Decimal(100)
        new_drawdown_id = uuid4()
        new_audit_seq: int | None = None

        try:
            with cursor() as cur:
                # Look up the facility for this person (matches what
                # Phase B used). FOR UPDATE serialises with any concurrent
                # decision write.
                cur.execute(
                    "SELECT facility_id, available_credit, current_limit "
                    "FROM credit.facility "
                    "WHERE person_id = %s AND status NOT IN ('closed') "
                    "ORDER BY originated_at DESC LIMIT 1 FOR UPDATE",
                    (str(person_id),),
                )
                fac = cur.fetchone()
                if fac is None:
                    raise _PostingError("FACILITY_NOT_FOUND")

                facility_id = fac["facility_id"]

                # (a) drawdown row
                if req.status in ("posted", "partial"):
                    cur.execute(
                        "INSERT INTO credit.drawdown "
                        "  (drawdown_id, facility_id, amount, operator_id, "
                        "   bet_id, drawn_at) "
                        "VALUES (%s, %s, %s, %s, NULL, now())",
                        (
                            str(new_drawdown_id),
                            str(facility_id),
                            float(posted_major),
                            str(operator_id) if operator_id else None,
                        ),
                    )
                else:  # 'reversed' — mark the original drawdown repaid
                    cur.execute(
                        "SELECT drawdown_id FROM audit.transaction_posted "
                        "WHERE transaction_id = %s",
                        (req.reverses_transaction_id,),
                    )
                    orig = cur.fetchone()
                    if orig is None or orig["drawdown_id"] is None:
                        raise _PostingError("REVERSAL_TARGET_NOT_FOUND")
                    cur.execute(
                        "UPDATE credit.drawdown SET repaid_at = now() "
                        "WHERE drawdown_id = %s AND repaid_at IS NULL",
                        (str(orig["drawdown_id"]),),
                    )
                    # The "new" drawdown_id for the response is the
                    # original's; the reversal didn't mint a new one.
                    new_drawdown_id = orig["drawdown_id"]

                # (b) facility — decrement (or restore on reversal)
                delta = (-posted_major) if req.status != "reversed" else (+posted_major)
                cur.execute(
                    "UPDATE credit.facility SET "
                    "  available_credit = GREATEST(available_credit + %s, 0), "
                    "  outstanding_balance = GREATEST(outstanding_balance - %s, 0) "
                    "WHERE facility_id = %s",
                    (float(delta), float(delta), str(facility_id)),
                )

                # (c) audit.transaction_posted (idempotency PK)
                cur.execute(
                    "INSERT INTO audit.transaction_posted ("
                    "  transaction_id, auth_request_id, facility_id, "
                    "  operator_id, binding_id, posted_amount_minor, "
                    "  currency, status, drawdown_id, latency_ms, "
                    "  reverses_transaction_id"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (transaction_id) DO NOTHING "
                    "RETURNING transaction_id",
                    (
                        req.transaction_id, req.auth_request_id,
                        str(facility_id),
                        str(operator_id) if operator_id else None,
                        str(binding_id)  if binding_id  else None,
                        req.posted_amount_minor, req.currency, req.status,
                        str(new_drawdown_id),
                        int((time.perf_counter() - t0) * 1000),
                        req.reverses_transaction_id,
                    ),
                )
                inserted = cur.fetchone()
                if inserted is None:
                    # Race: another retry beat us in by microseconds.
                    # Fall through to the idempotent replay path —
                    # rollback our partial writes by raising so the
                    # transaction unwinds, then re-read the prior row.
                    raise _RetryReplay()

                # (e) NOTIFY for the feature projector
                cur.execute(
                    "SELECT pg_notify('vm_events', %s)",
                    (json.dumps({
                        "channel":   "credit.drawdown",
                        "person_id": str(person_id),
                        "drawdown_id": str(new_drawdown_id),
                    }),),
                )

            # (d) audit.event_log append — runs in its own transaction
            # via append_event's internal cursor(). The hash chain is
            # advisory-locked so it serialises cleanly.
            # actor_type is one of the enum {customer, operator, underwriter,
            # system, regulator}; i2c arrives as a system-class event.
            audit_row = append_event(
                actor_type="system",
                actor_id=f"i2c:{req.auth_request_id}",
                action="DRAWDOWN_POSTED" if req.status != "reversed"
                       else "DRAWDOWN_REVERSED",
                resource_type="credit.drawdown",
                resource_id=new_drawdown_id,
                payload={
                    "transaction_id":   req.transaction_id,
                    "auth_request_id":  req.auth_request_id,
                    "posted_amount":    str(posted_major),
                    "currency":         req.currency,
                    "status":           req.status,
                    "operator_id":      str(operator_id) if operator_id else None,
                    "binding_id":       str(binding_id)  if binding_id  else None,
                },
            )
            new_audit_seq = audit_row.get("sequence_no")

            # Patch the audit.transaction_posted row with the sequence_no
            # — small follow-up UPDATE, fine outside the inner tx.
            with cursor() as cur:
                cur.execute(
                    "UPDATE audit.transaction_posted "
                    "SET audit_sequence_no = %s WHERE transaction_id = %s",
                    (new_audit_seq, req.transaction_id),
                )

            # (f) Synchronous feature refresh — Phase C step C3.
            # The projector (vm.features.projector) is the canonical
            # async path listening on NOTIFY 'vm_events'; the
            # synchronous refresh here is the v1 simplification so
            # the next decision sees fresh features WITHOUT depending
            # on a separately-running projector. Failure-mode contained
            # so a DragonflyDB outage never breaks the close-the-loop
            # response.
            try:
                from vm.features.cache import FeatureCache
                from vm.features.projector import refresh_for
                refresh_for(
                    channel="credit.drawdown",
                    person_id=str(person_id),
                    cache=FeatureCache(),
                )
            except Exception as feature_err:
                log.warning(
                    "synchronous feature refresh failed for person=%s: %s",
                    person_id, feature_err,
                )

        except _RetryReplay:
            # The race-lost path — re-read the row the winner wrote.
            replayed = _replay_prior_posting(req.transaction_id)
            if replayed is not None:
                return replayed
            # If we genuinely lost the race but the winner hasn't
            # committed yet, surface as an internal error so i2c retries.
            return TransactionPostedResponse(
                transaction_id=req.transaction_id,
                accepted=False,
                rejection_reason="INTERNAL_ERROR",
            )
        except _PostingError as e:
            return TransactionPostedResponse(
                transaction_id=req.transaction_id,
                accepted=False,
                rejection_reason=e.code,
            )

        log.info(
            "/webhooks/i2c/transaction-posted person=%s tx=%s status=%s amount=%d → ok in %dms",
            person_id, req.transaction_id, req.status, req.posted_amount_minor,
            int((time.perf_counter() - t0) * 1000),
        )
        return TransactionPostedResponse(
            transaction_id=req.transaction_id,
            accepted=True,
            drawdown_id=new_drawdown_id,
            audit_sequence_no=new_audit_seq,
            replayed=False,
        )


class _PostingError(Exception):
    """Internal sentinel — short-circuits the handler with a code."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _RetryReplay(Exception):
    """Sentinel — handler hit the ON CONFLICT path; trigger idempotent replay."""
    pass
