"""Patent §1(d-g) — literal two-tier cash-then-credit arithmetic.

The patent's claim 1(d-g) text:
    (d) comparing a cost S of a gambling transaction requested by the user
        with a cash balance C previously established by the user
    (e) wherein if the cost S is less than or equal to the cash balance C,
        updating the cash balance C to a new value C-S, authorizing the
        gambling transaction and skipping to step (h)
    (f) comparing the difference S-C to the credit balance X previously
        established
    (g) wherein if the difference S-C is less than or equal to the credit
        balance X, updating the cash balance C to zero, updating the credit
        balance X to a new value C+X-S, and authorizing the gambling
        transaction

This node operationalises that arithmetic explicitly so the audit chain
carries a row proving the patent's comparison was performed. The decision
is contributed to `tier1_firings` as a synthetic rule R000_PATENT_CLAIM_1
so the existing winner-resolution logic naturally honors it: an
INSUFFICIENT_FUNDS firing has effect=DECLINE which wins over any other
tier-2 AUTHORISE, satisfying the patent's hard-limit semantics.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from vm.audit.hash_chain import append_event

log = logging.getLogger("vm.governor.two_tier")


_PATENT_RULE_ID = "R000_PATENT_CLAIM_1"


def _safe_decimal(x: Any, default: str = "0") -> Decimal:
    try:
        return Decimal(str(x if x is not None else default))
    except Exception:
        return Decimal(default)


def two_tier_balance_check(state: dict) -> dict:
    """Compute the patent §1(d-g) two-tier verdict.

    Reads:
      - state.facility.cash_balance     → C
      - state.facility.current_limit    → X
      - state.event_ctx.drawdown.amount → S

    Writes:
      - state.two_tier_verdict          → 'cash_only' | 'cash_plus_credit' | 'insufficient'
      - state.two_tier_new_cash         → C after the transaction (or None if insufficient)
      - state.two_tier_new_credit       → X after the transaction (or None if insufficient)
      - extends state.tier1_firings with a synthetic R000 firing when DECLINE

    Idempotent and side-effect-free for facility writes — commit_effects
    is the only node that mutates credit.facility. This node just
    REASONS about the arithmetic and audits the reasoning.
    """
    facility = state.get("facility") or {}
    drawdown = (state.get("event_ctx") or {}).get("drawdown") or {}

    C = _safe_decimal(facility.get("cash_balance"))
    X = _safe_decimal(facility.get("current_limit"))
    S = _safe_decimal(drawdown.get("amount"))

    # The patent's literal arithmetic:
    if S <= C:
        verdict = "cash_only"
        new_cash   = C - S
        new_credit = X
        rule_effect = "authorise"
    elif (S - C) <= X:
        verdict = "cash_plus_credit"
        new_cash   = Decimal("0")
        new_credit = C + X - S   # exactly the patent's §1(g) formula
        rule_effect = "authorise"
    else:
        verdict = "insufficient"
        new_cash   = None
        new_credit = None
        rule_effect = "decline"

    # Emit a hash-chained audit row carrying the literal arithmetic.
    append_event(
        actor_type="system",
        actor_id=state.get("actor_id") or "governor",
        action="GOVERNOR_TWO_TIER_CHECK",
        resource_type="credit.facility",
        resource_id=facility.get("facility_id"),
        payload={
            "patent_claim":     "§1(d-g)",
            "verdict":          verdict,
            "cost_S":           str(S),
            "cash_balance_C":   str(C),
            "credit_balance_X": str(X),
            "new_cash":         str(new_cash) if new_cash is not None else None,
            "new_credit":       str(new_credit) if new_credit is not None else None,
        },
    )

    # Synthetic firing — feeds the existing winner-resolution machinery.
    synthetic_firing = {
        "rule_id":      _PATENT_RULE_ID,
        "rule_version": 1,
        "tier":         1,
        "effect":       rule_effect,
        "priority":     1000,            # highest — patent claim is hard-limit
        "status":       "active",
        "reason_code":  "INSUFFICIENT_FUNDS" if verdict == "insufficient"
                        else "PATENT_CLAIM_1_AUTHORISE",
        "cites":        ["us_pat_12_573_261_b2"],
        "threshold_provenance": "us_pat_12_573_261_b2",
        "feature_snapshot": {
            "feature.cost_S":           float(S),
            "feature.cash_balance_C":   float(C),
            "feature.credit_balance_X": float(X),
            "feature.two_tier_verdict": verdict,
        },
    }

    # Only contribute a tier-1 firing when DECLINE — an AUTHORISE here
    # would crowd out the rules engine and falsely override a TIER-2
    # harm-pattern DECLINE. Patent §1 is a HARD GATE, not a soft authorise.
    tier1 = list(state.get("tier1_firings") or [])
    if verdict == "insufficient":
        tier1.append(synthetic_firing)

    return {
        "two_tier_verdict":   verdict,
        "two_tier_new_cash":   str(new_cash) if new_cash is not None else None,
        "two_tier_new_credit": str(new_credit) if new_credit is not None else None,
        "tier1_firings":       tier1,
    }
