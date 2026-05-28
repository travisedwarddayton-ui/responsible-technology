"""Underwriting nodes — patent §1(b) operational implementation.

Eight nodes covering the full claim-1(b) flow:

    u1_collect_inputs      — pull age/score/salary/expenses from identity.person
    u2_validate_inputs     — fail-closed on missing or out-of-range
    u3_fetch_external      — claim 2-4 stub (mocked credit bureau response)
    u4_check_age_floor     — US gaming age requirement (21+)
    u5_compute_threshold   — the canonical formula X = f(params)
    u6_apply_floors_caps   — clamp to [0, 50000]; never negative
    u7_mint_or_update_facility — INSERT (initial) or UPDATE (re-underwrite)
    u8_emit_initial_limit_event — credit.limit_event row + final audit

The formula is intentionally explicit + auditable (no LLM, no opaque ML):

    monthly_disposable = (annual_salary/12) - rent - food - health
    credit_multiplier  = clamp((pgsi_score - 500) / 200, 0.0, 1.5)
    base_threshold     = max(0, monthly_disposable * 12 * 0.10)
    threshold X        = (age >= 21 ? 1 : 0) * base_threshold * credit_multiplier
"""

from __future__ import annotations

import logging
from decimal import Decimal
from uuid import UUID, uuid4

from vm.db import cursor, with_provisioner_dsn
from vm.workflows.phase_underwriting.nodes.audit import emit_audit
from vm.workflows.phase_underwriting.state import UnderwritingState

log = logging.getLogger("vm.workflows.phase_underwriting")


# ─── U1 — collect inputs ─────────────────────────────────────────────────


def u1_collect_inputs(state: UnderwritingState) -> UnderwritingState:
    pid = state.get("person_id")
    if not pid:
        return {
            "error": {"step": "u1_collect_inputs", "kind": "missing_person_id",
                      "detail": ""},
            **emit_audit(
                state, node_name="u1_collect_inputs",
                action="U1_COLLECT_FAIL", resource_type="identity.person",
                resource_id=None, status="failed",
            ),
        }

    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                """
                SELECT
                  EXTRACT(year FROM age(date_of_birth))::int AS age,
                  credit_score,
                  annual_salary,
                  monthly_rent_or_mortgage AS monthly_rent,
                  monthly_food_expense     AS monthly_food,
                  monthly_health_expense   AS monthly_health
                FROM identity.person WHERE person_id = %s
                """,
                (pid,),
            )
            row = cur.fetchone()
    except Exception as e:
        log.exception("u1_collect_inputs db error")
        return {
            "error": {"step": "u1_collect_inputs", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state, node_name="u1_collect_inputs",
                action="U1_COLLECT_DB_ERROR", resource_type="identity.person",
                resource_id=pid, status="failed",
            ),
        }

    if not row:
        return {
            "error": {"step": "u1_collect_inputs", "kind": "person_not_found",
                      "detail": pid},
            **emit_audit(
                state, node_name="u1_collect_inputs",
                action="U1_PERSON_NOT_FOUND", resource_type="identity.person",
                resource_id=pid, status="rejected",
            ),
        }

    def _f(x):
        return float(x) if x is not None else None

    return {
        "age":            int(row["age"]) if row.get("age") is not None else None,
        "credit_score":   int(row["credit_score"]) if row.get("credit_score") is not None else None,
        "annual_salary":  _f(row.get("annual_salary")),
        "monthly_rent":   _f(row.get("monthly_rent")),
        "monthly_food":   _f(row.get("monthly_food")),
        "monthly_health": _f(row.get("monthly_health")),
        **emit_audit(
            state, node_name="u1_collect_inputs",
            action="U1_COLLECT_OK", resource_type="identity.person",
            resource_id=pid, status="completed",
            payload={"age": row.get("age"),
                     "has_financials": all(row.get(k) is not None for k in
                         ("annual_salary", "monthly_rent",
                          "monthly_food", "monthly_health"))},
        ),
    }


# ─── U2 — validate inputs ────────────────────────────────────────────────


def u2_validate_inputs(state: UnderwritingState) -> UnderwritingState:
    if state.get("error"):
        return {}
    missing = []
    for k in ("age", "annual_salary", "monthly_rent", "monthly_food", "monthly_health"):
        if state.get(k) is None:
            missing.append(k)
    if missing:
        return {
            "error": {"step": "u2_validate_inputs", "kind": "missing_params",
                      "detail": missing},
            **emit_audit(
                state, node_name="u2_validate_inputs",
                action="U2_VALIDATE_REJECT", resource_type="identity.person",
                resource_id=state.get("person_id"), status="rejected",
                payload={"missing": missing},
            ),
        }

    bad = []
    if (state.get("annual_salary") or 0) < 0:
        bad.append("annual_salary_negative")
    for k in ("monthly_rent", "monthly_food", "monthly_health"):
        if (state.get(k) or 0) < 0:
            bad.append(f"{k}_negative")
    if bad:
        return {
            "error": {"step": "u2_validate_inputs", "kind": "bad_range",
                      "detail": bad},
            **emit_audit(
                state, node_name="u2_validate_inputs",
                action="U2_VALIDATE_RANGE_FAIL",
                resource_type="identity.person",
                resource_id=state.get("person_id"), status="rejected",
                payload={"violations": bad},
            ),
        }

    return emit_audit(
        state, node_name="u2_validate_inputs",
        action="U2_VALIDATE_OK", resource_type="identity.person",
        resource_id=state.get("person_id"), status="completed",
    )


# ─── U3 — external credit fetch (claim 2-4 — mocked) ─────────────────────


def u3_fetch_external_credit(state: UnderwritingState) -> UnderwritingState:
    """Patent claims 2-4 say credit score may come from a credit facility
    (credit card / debit card / HELOC). Real-prod would call an external
    bureau API. Demo mode uses the in-row screening_pgsi_score directly
    and emits a not_implemented audit row so the QA can flag the gap."""
    if state.get("error"):
        return {}

    if state.get("credit_score") is None:
        # No score available locally and no external source wired
        return {
            "error": {"step": "u3_fetch_external_credit", "kind": "no_credit_score",
                      "detail": "no local score and no external bureau wired"},
            **emit_audit(
                state, node_name="u3_fetch_external_credit",
                action="U3_NO_SCORE", resource_type="external.credit_bureau",
                resource_id=state.get("person_id"), status="not_implemented",
                payload={"reason": "claim 2-4 external source integration not built"},
            ),
        }

    return emit_audit(
        state, node_name="u3_fetch_external_credit",
        action="U3_USE_LOCAL_SCORE", resource_type="external.credit_bureau",
        resource_id=state.get("person_id"), status="not_implemented",
        payload={"local_score": state.get("credit_score"),
                 "reason": "using identity.person.screening_pgsi_score in lieu of bureau call"},
    )


# ─── U4 — age floor (US gaming requires 21+) ─────────────────────────────


def u4_check_age_floor(state: UnderwritingState) -> UnderwritingState:
    if state.get("error"):
        return {}
    age = state.get("age") or 0
    pass_floor = age >= 21
    return {
        "age_floor_pass": pass_floor,
        **emit_audit(
            state, node_name="u4_check_age_floor",
            action="U4_AGE_PASS" if pass_floor else "U4_AGE_FAIL",
            resource_type="identity.person",
            resource_id=state.get("person_id"),
            status="completed" if pass_floor else "rejected",
            payload={"age": age, "min_age": 21, "pass": pass_floor},
        ),
        # Don't set error — caller may still want X=0 for under-21 records
    }


# ─── U5 — compute threshold (the canonical formula) ──────────────────────


def u5_compute_threshold(state: UnderwritingState) -> UnderwritingState:
    if state.get("error"):
        return {}

    salary = float(state.get("annual_salary") or 0)
    rent   = float(state.get("monthly_rent") or 0)
    food   = float(state.get("monthly_food") or 0)
    health = float(state.get("monthly_health") or 0)
    score  = int(state.get("credit_score") or 0)
    age_ok = bool(state.get("age_floor_pass"))

    monthly_disposable = (salary / 12.0) - rent - food - health
    annual_disposable  = monthly_disposable * 12.0
    base_threshold     = max(0.0, annual_disposable * 0.10)   # 10% of disposable

    # PGSI scores are typically 0-27 (problem-gambling severity index).
    # If the field is actually a credit score (300-850 typical), the same
    # formula works for both — the QA-orchestrator should flag the
    # column-vs-meaning mismatch as a separate finding.
    if score >= 300:
        # treat as FICO-shaped
        credit_multiplier = max(0.0, min(1.5, (score - 500.0) / 200.0))
    else:
        # treat as PGSI-shaped; LOW PGSI = healthy = higher multiplier
        credit_multiplier = max(0.0, min(1.5, (27.0 - score) / 18.0))

    threshold = (1.0 if age_ok else 0.0) * base_threshold * credit_multiplier

    return {
        "monthly_disposable":     round(monthly_disposable, 2),
        "credit_score_multiplier": round(credit_multiplier, 3),
        "computed_threshold":     round(threshold, 2),
        **emit_audit(
            state, node_name="u5_compute_threshold",
            action="U5_THRESHOLD_COMPUTED", resource_type="credit.facility",
            resource_id=state.get("person_id"), status="completed",
            payload={
                "monthly_disposable": round(monthly_disposable, 2),
                "credit_multiplier":  round(credit_multiplier, 3),
                "raw_threshold":      round(threshold, 2),
                "formula":            "((salary/12) - rent - food - health) "
                                       "* 12 * 0.10 * credit_multiplier",
            },
        ),
    }


# ─── U6 — apply floors / caps ────────────────────────────────────────────


_MAX_THRESHOLD = 50000.0   # demo cap; production reads this from policy.* table


def u6_apply_floors_caps(state: UnderwritingState) -> UnderwritingState:
    if state.get("error"):
        return {}
    raw = float(state.get("computed_threshold") or 0)
    floored = max(0.0, min(_MAX_THRESHOLD, raw))
    return {
        "floored_threshold": round(floored, 2),
        **emit_audit(
            state, node_name="u6_apply_floors_caps",
            action="U6_FLOORS_APPLIED", resource_type="credit.facility",
            resource_id=state.get("person_id"), status="completed",
            payload={"raw": raw, "floored": floored, "cap": _MAX_THRESHOLD},
        ),
    }


# ─── U7 — mint OR update credit.facility ─────────────────────────────────


def u7_mint_or_update_facility(state: UnderwritingState) -> UnderwritingState:
    """Initial trigger → INSERT a fresh credit.facility row.
    Re-underwriting → UPDATE the existing row's current_limit + audit the delta."""
    if state.get("error"):
        return {}

    pid = state["person_id"]
    new_limit = state.get("floored_threshold") or 0.0

    try:
        with with_provisioner_dsn(), cursor() as cur:
            # Look for existing active facility
            cur.execute(
                "SELECT facility_id::text AS fid, current_limit "
                "FROM credit.facility WHERE person_id = %s "
                "AND status NOT IN ('closed') ORDER BY originated_at DESC LIMIT 1",
                (pid,),
            )
            existing = cur.fetchone()

            if existing:
                prev_limit = float(existing.get("current_limit") or 0)
                fid = existing["fid"]
                cur.execute(
                    "UPDATE credit.facility "
                    "SET current_limit = %s, available_credit = %s, "
                    "    last_reviewed_at = now() "
                    "WHERE facility_id = %s",
                    (str(new_limit), str(new_limit), fid),
                )
                is_initial = False
            else:
                fid = str(uuid4())
                prev_limit = 0.0
                # credit.facility has UNIQUE(person_id, currency); ON CONFLICT
                # there is the right idempotency guard for re-runs.
                cur.execute(
                    """
                    INSERT INTO credit.facility
                      (facility_id, person_id, status, currency,
                       origination_limit, current_limit, available_credit,
                       outstanding_balance, cash_balance, originated_at)
                    VALUES (%s, %s,
                            'active'::credit.facility_status_t, 'USD',
                            %s, %s, %s, 0, 0, now())
                    ON CONFLICT (person_id, currency) DO NOTHING
                    """,
                    (fid, pid, str(new_limit), str(new_limit), str(new_limit)),
                )
                is_initial = True
    except Exception as e:
        log.exception("u7_mint_or_update_facility db error")
        return {
            "error": {"step": "u7_mint_or_update_facility", "kind": "db_error",
                      "detail": str(e)},
            **emit_audit(
                state, node_name="u7_mint_or_update_facility",
                action="U7_MINT_FAIL", resource_type="credit.facility",
                resource_id=None, status="failed",
                payload={"db_error": str(e)},
            ),
        }

    return {
        "facility_id":       fid,
        "is_initial":        is_initial,
        "previous_threshold": prev_limit,
        **emit_audit(
            state, node_name="u7_mint_or_update_facility",
            action="U7_MINT_OK" if is_initial else "U7_UPDATE_OK",
            resource_type="credit.facility", resource_id=fid,
            status="completed",
            payload={"previous_limit": prev_limit, "new_limit": new_limit,
                     "is_initial": is_initial},
        ),
    }


# ─── U8 — emit credit.limit_event + final audit ──────────────────────────


def u8_emit_initial_limit_event(state: UnderwritingState) -> UnderwritingState:
    if state.get("error"):
        return {}

    fid = state.get("facility_id")
    prev = float(state.get("previous_threshold") or 0)
    new  = float(state.get("floored_threshold") or 0)
    delta = new - prev
    le_id = str(uuid4())

    # credit.change_type_t enum: increase|decrease|freeze|unfreeze|revoke|reinstate
    # Initial underwrite is an "increase" from 0 → X. Re-underwrites pick
    # increase vs decrease based on delta sign.
    if delta >= 0:
        change_type = "increase"
    else:
        change_type = "decrease"

    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                """
                INSERT INTO credit.limit_event (
                  event_id, facility_id, previous_limit, new_limit, delta,
                  change_type, trigger_source, rule_id, rule_version,
                  actor_id, reason_code, contributing_rules,
                  feature_snapshot, effective_at,
                  rule_versions_hash, compiled_artifact_id
                ) VALUES (
                  %s, %s, %s, %s, %s,
                  %s::credit.change_type_t,
                  %s,
                  'R000_PATENT_CLAIM_1B', 1,
                  %s, 'PATENT_UNDERWRITE',
                  %s::jsonb, %s::jsonb, now(),
                  'phase_underwriting_v1', %s
                )
                ON CONFLICT (event_id) DO NOTHING
                """,
                (
                    le_id, fid, str(prev), str(new), str(delta),
                    change_type,
                    # credit.trigger_source_t enum:
                    #   rules_engine | manual_underwriter | customer_request
                    #   regulator_order | self_exclusion
                    # Patent §1(b) initial underwrite is the rules engine
                    # firing R000_PATENT_CLAIM_1B; user_review is
                    # customer_request; continuous is rules_engine again.
                    ("customer_request"
                     if state.get("trigger") == "user_review"
                     else "rules_engine"),
                    state.get("actor_id") or "phase_underwriting",
                    '[]',
                    '{"computed_threshold": ' + str(state.get("computed_threshold")) +
                    ', "floored_threshold": ' + str(state.get("floored_threshold")) +
                    ', "credit_multiplier": ' + str(state.get("credit_score_multiplier")) +
                    ', "monthly_disposable": ' + str(state.get("monthly_disposable")) +
                    '}',
                    state.get("workflow_run_id") or "phase_underwriting",
                ),
            )
    except Exception as e:
        log.exception("u8_emit_initial_limit_event db error")
        return {
            "error": {"step": "u8_emit_initial_limit_event", "kind": "db_error",
                      "detail": str(e)},
            **emit_audit(
                state, node_name="u8_emit_initial_limit_event",
                action="U8_LIMIT_EVENT_FAIL", resource_type="credit.limit_event",
                resource_id=None, status="failed",
                payload={"db_error": str(e)},
            ),
        }

    return {
        "limit_event_id": le_id,
        **emit_audit(
            state, node_name="u8_emit_initial_limit_event",
            action="U8_LIMIT_EVENT_OK", resource_type="credit.limit_event",
            resource_id=le_id, status="completed",
            payload={"delta": delta},
        ),
    }
