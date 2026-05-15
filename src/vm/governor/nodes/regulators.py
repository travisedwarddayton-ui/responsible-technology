"""Regulator nodes — the regulatory sweep, written fresh (ADR-018).

This module re-implements the rule-evaluation sweep, the restrictiveness
ordering, and the winner-resolution logic from scratch. It does NOT
import from vm.evaluator. The ONLY shared primitive is `vm.rules.dsl.
eval_expr` — the pure DSL evaluator (same DSL on both sides; no
sense having two parsers of the same language).

Why fresh: the differential ledger between governor and Evaluator
is the regression catcher. Two independent implementations of the
same regulation either agree exactly, or the ledger writes a row
and CI fails. Day-one meaningful, not zero-by-construction.

Three nodes:
    regulate_tier1 — sweep tier=1 rules; emit firings + shadow firings
    regulate_tier2 — sweep tier=2 rules; emit firings + shadow firings
    resolve_outcome — produce winner + decision + reason_code per
                      ADR-016 wording
"""

from __future__ import annotations

import logging
from typing import Any

from vm.governor.state import GovernorState
from vm.rules.dsl import DSLError, compile_expr, eval_expr

log = logging.getLogger("vm.governor.regulators")


# ── Restrictiveness ordering (independent of vm.evaluator) ─────────────


# Higher index = more restrictive. Identical to vm.evaluator.engine
# by design — the regulator's ORDERING is part of the patent claim
# (most-restrictive wins). Independence comes from the rest of the
# sweep, not from disagreeing about the ordering itself.
_EFFECT_ORDER: tuple[str, ...] = (
    "alert",            # 0 — observation only
    "require_review",   # 1
    "increase",         # 2 — relaxes
    "decrease",         # 3
    "block_drawdown",   # 4
    "freeze",           # 5
    "unfreeze",         # 6 — same level as freeze for ordering
    "revoke",           # 7 — most restrictive
)


def _restrictiveness(effect: str) -> int:
    """Return the rank of an effect in the restrictiveness ordering."""
    try:
        return _EFFECT_ORDER.index(effect)
    except ValueError:
        # Unknown effects rank lowest so a typo doesn't accidentally
        # win against a known restrictive rule.
        return -1


# Effects that map to the spec's three decision states (ADR-016).
_HARD_DECLINE_EFFECTS = frozenset({"block_drawdown", "freeze", "revoke"})
_SOFT_SIGNAL_EFFECTS  = frozenset({"alert", "require_review", "decrease"})


# ── Sweep helpers ──────────────────────────────────────────────────────


def _build_eval_context(state: GovernorState) -> dict[str, Any]:
    """Assemble the dict eval_expr binds against.

    Matches the shape vm.evaluator.engine builds (so a rule's condition
    DSL is portable across implementations). Variables:
      person.*       identity flags, age, jurisdiction
      facility.*     credit-facility row
      feature.*      DragonflyDB hot features
      drawdown.*     event_ctx['drawdown'] — amount, etc.
      deposit.*      event_ctx['deposit']
      limit_change.* event_ctx['limit_change']
      jurisdiction.* {code, banned_list}
    """
    event_ctx = state.get("event_ctx") or {}
    return {
        "person":       state.get("person") or {},
        "facility":     state.get("facility") or {},
        "feature":      state.get("features") or {},
        "drawdown":     event_ctx.get("drawdown") or {},
        "deposit":      event_ctx.get("deposit") or {},
        "limit_change": event_ctx.get("limit_change") or {},
        "jurisdiction": {
            "code":        state.get("jurisdiction") or "",
            "banned_list": [],
        },
    }


def _rule_fires(rule: dict[str, Any], ctx: dict[str, Any]) -> bool:
    """Evaluate one rule's condition_dsl against the context.

    On DSL/evaluation errors the rule does NOT fire — the same fail-
    closed posture vm.evaluator uses. The rule's existence with a
    broken predicate would otherwise let a rule deploy quietly
    disappear from the active set. Logged for forensics.
    """
    try:
        ast = compile_expr((rule.get("condition_dsl") or "false").strip())
    except DSLError as e:
        log.warning("rule %s has malformed condition_dsl: %s",
                    rule.get("id"), e)
        return False
    try:
        return bool(eval_expr(ast, ctx))
    except Exception as e:
        log.warning("rule %s evaluation raised: %s", rule.get("id"), e)
        return False


def _firing_from_rule(
    rule: dict[str, Any], ctx: dict[str, Any],
) -> dict[str, Any]:
    """Project a rule + context into the firing record we store on state.

    Same field set vm.evaluator.engine's RuleFiring carries — so the
    governor's firing list is comparable column-by-column to the
    Evaluator's list (load-bearing for the differential ledger)."""
    reads = rule.get("reads") or ()
    feat_snapshot = {
        k: (ctx.get("feature") or {}).get(k.split(".")[-1])
        for k in reads if k.startswith("feature.")
    }
    carries = rule.get("carries") or ()
    return {
        "rule_id":              rule["id"],
        "rule_name":            rule.get("name", ""),
        "rule_version":         int(rule.get("version") or 1),
        "tier":                 int(rule.get("tier") or 2),
        "effect":               rule.get("effect") or "alert",
        "priority":             int(rule.get("priority") or 0),
        "status":               rule.get("status") or "active",
        "reason_code":          carries[0] if carries else None,
        "cites":                list(rule.get("cites") or ()),
        "threshold_provenance": rule.get("threshold_provenance") or "",
        "feature_snapshot":     feat_snapshot,
    }


def _sweep_tier(state: GovernorState, *, tier: int) -> tuple[list[dict], list[dict]]:
    """Walk every rule in `state.rules` matching `tier`; produce
    (active_firings, shadow_firings)."""
    ctx = _build_eval_context(state)
    active: list[dict] = []
    shadow: list[dict] = []
    for rule in state.get("rules") or []:
        if int(rule.get("tier") or 2) != tier:
            continue
        if not _rule_fires(rule, ctx):
            continue
        firing = _firing_from_rule(rule, ctx)
        status = rule.get("status")
        if status == "active":
            active.append(firing)
        elif status == "shadow":
            shadow.append(firing)
        # other statuses (deprecated, etc.) don't fire
    return active, shadow


# ── Node implementations ───────────────────────────────────────────────


def regulate_tier1(state: GovernorState) -> GovernorState:
    """Tier-1 hard-limit sweep. Always wins over Tier-2 (architecture §6)."""
    active, shadow = _sweep_tier(state, tier=1)
    return {"tier1_firings": active,
            "shadow_firings": (state.get("shadow_firings") or []) + shadow}


def regulate_tier2(state: GovernorState) -> GovernorState:
    """Tier-2 declarative rule sweep."""
    active, shadow = _sweep_tier(state, tier=2)
    return {"tier2_firings": active,
            "shadow_firings": (state.get("shadow_firings") or []) + shadow}


def resolve_outcome(state: GovernorState) -> GovernorState:
    """Pick the winner and produce the decision-string per ADR-016.

    Two-stage ordering — same patent-defensible rule the Evaluator uses:
      1. Tier-1 ALWAYS wins over Tier-2 if any Tier-1 firing exists.
      2. Within the active pool: most-restrictive > priority > lex(rule_id).
    """
    tier1 = state.get("tier1_firings") or []
    tier2 = state.get("tier2_firings") or []
    pool = tier1 if tier1 else tier2

    if not pool:
        return {
            "winning_rule": {},
            "decision":     "AUTHORISE",
            "reason_code":  None,
        }

    winner = max(
        pool,
        key=lambda f: (
            _restrictiveness(f["effect"]),
            int(f.get("priority") or 0),
            f["rule_id"],
        ),
    )

    effect = winner.get("effect", "")
    if effect in _HARD_DECLINE_EFFECTS:
        decision_str = "DECLINE"
    elif effect in _SOFT_SIGNAL_EFFECTS:
        decision_str = "DECLINE_WITH_REASON"
    else:
        # increase / unfreeze etc. — limit-relaxing. Authorise.
        decision_str = "AUTHORISE"

    return {
        "winning_rule": winner,
        "decision":     decision_str,
        "reason_code":  winner.get("reason_code") if decision_str != "AUTHORISE" else None,
    }
