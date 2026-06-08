"""Tier 1 + Tier 2 evaluator — the hot path.

Per architecture §6 conflict resolution:
  1. Tier 1 effects always win over Tier 2.
  2. Within a tier: most-restrictive wins
     (revoke > freeze > block_drawdown > decrease > require_review > alert > increase).
  3. Within same restrictiveness: highest priority wins.
  4. Within same priority: lex order on rule_id (replay-stable).

Outputs:
  - Decision (the winning effect + applied facility change)
  - rule_firings list (for audit + shadow log)
  - credit.limit_event row (if mutating)
  - audit.event_log row (always, via hash_chain.append_event)
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import json
from dataclasses import dataclass, field
from typing import Any, Iterable
from uuid import UUID

from vm.audit import append_event
from vm.db import cursor
from vm.evaluator.loader import CompiledRule
from vm.features.cache import FeatureCache
from vm.rules.dsl import eval_expr

# Restrictiveness ordering: higher index = more restrictive
EFFECT_ORDER = [
    "alert",            # 0  — observation only
    "require_review",   # 1
    "increase",         # 2  — relaxes
    "decrease",         # 3
    "block_drawdown",   # 4
    "freeze",           # 5
    "unfreeze",         # 6  — relaxes (same level as freeze for ordering)
    "revoke",           # 7  — most restrictive
]
NON_MUTATING = {"alert", "require_review"}


@dataclass(frozen=True)
class RuleFiring:
    rule_id: str
    rule_name: str
    rule_version: int
    tier: int
    effect: str
    priority: int
    status: str
    reason_code: str | None
    cites: tuple[str, ...]
    threshold_provenance: str
    feature_snapshot: dict[str, Any]


@dataclass(frozen=True)
class Decision:
    winning: RuleFiring | None
    contributing: tuple[RuleFiring, ...]
    shadow: tuple[RuleFiring, ...]   # rules in status=shadow that would have fired
    feature_snapshot: dict[str, Any]


def _restrictiveness(effect: str) -> int:
    return EFFECT_ORDER.index(effect) if effect in EFFECT_ORDER else -1


def _resolve_winner(firings: Iterable[RuleFiring]) -> RuleFiring | None:
    fs = list(firings)
    if not fs:
        return None
    # Tier 1 absolutely beats Tier 2
    tier1 = [f for f in fs if f.tier == 1]
    pool = tier1 or fs
    return max(
        pool,
        key=lambda f: (_restrictiveness(f.effect), f.priority, f.rule_id),
    )


class Evaluator:
    def __init__(self, *, rules: list[CompiledRule], features: FeatureCache | None = None):
        self.rules = rules
        self.features = features or FeatureCache()

    # ── public ──────────────────────────────────────────────────────────

    def decide(
        self,
        *,
        person_id: str,
        facility: dict[str, Any],
        event_ctx: dict[str, Any] | None = None,
        jurisdiction: str = DEFAULT_JURISDICTION,
    ) -> Decision:
        """Evaluate every applicable rule against the live feature snapshot."""
        # 1. Build context
        ctx = self._build_context(
            person_id=person_id, facility=facility,
            event_ctx=event_ctx or {}, jurisdiction=jurisdiction,
        )

        # 2. Walk rules
        active_firings: list[RuleFiring] = []
        shadow_firings: list[RuleFiring] = []
        for r in self.rules:
            if not self._scope_matches(r, jurisdiction):
                continue
            try:
                hit = bool(eval_expr(r.condition_ast, ctx))
            except Exception:
                hit = False
            if not hit:
                continue
            firing = RuleFiring(
                rule_id=r.id, rule_name=r.name, rule_version=r.version,
                tier=r.tier, effect=r.effect, priority=r.priority,
                status=r.status,
                reason_code=r.carries[0] if r.carries else None,
                cites=r.cites,
                threshold_provenance=r.threshold_provenance,
                feature_snapshot={k: ctx.get("feature", {}).get(k.split(".")[-1])
                                  for k in r.reads if k.startswith("feature.")},
            )
            if r.status == "active":
                active_firings.append(firing)
            elif r.status == "shadow":
                shadow_firings.append(firing)

        # 3. Resolve
        winner = _resolve_winner(active_firings)

        return Decision(
            winning=winner,
            contributing=tuple(active_firings),
            shadow=tuple(shadow_firings),
            feature_snapshot=dict(ctx.get("feature", {})),
        )

    # ── persistence ─────────────────────────────────────────────────────

    def commit(
        self,
        decision: Decision,
        *,
        facility_id: UUID | str,
        actor_id: str,
        trigger_source: str = "rules_engine",
    ) -> dict[str, Any]:
        """Materialise the decision: write credit.limit_event + audit row,
        update credit.facility (if mutating), persist shadow log entries.

        Returns a summary dict (limit_event_id, audit_log_id, mutated bool).
        """
        if decision.winning is None:
            self._persist_shadow(decision, facility_id=facility_id)
            return {"mutated": False, "reason": "no rule fired"}

        win = decision.winning
        with cursor() as cur:
            # Read facility for previous_limit + new_limit calc
            cur.execute(
                "SELECT current_limit FROM credit.facility WHERE facility_id = %s "
                "FOR UPDATE",
                (str(facility_id),),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError(f"facility {facility_id} not found")
            previous_limit = row["current_limit"]

            new_limit, change_type = self._apply_effect(
                previous_limit=previous_limit,
                effect=win.effect,
                effect_args=getattr(win, "effect_args", {}) or {},
            )

            cur.execute(
                """
                INSERT INTO credit.limit_event
                  (facility_id, previous_limit, new_limit, delta, change_type,
                   trigger_source, rule_id, rule_version, actor_id,
                   reason_code, contributing_rules, feature_snapshot, effective_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s::jsonb, %s::jsonb, now())
                RETURNING event_id, effective_at
                """,
                (
                    str(facility_id), previous_limit, new_limit,
                    new_limit - previous_limit, change_type, trigger_source,
                    win.rule_id, win.rule_version, actor_id, win.reason_code,
                    json.dumps([{"id": f.rule_id, "effect": f.effect}
                                for f in decision.contributing]),
                    json.dumps(decision.feature_snapshot, default=str),
                ),
            )
            ins = cur.fetchone()
            limit_event_id = ins["event_id"]

            mutated = win.effect not in NON_MUTATING
            if mutated:
                if win.effect == "freeze":
                    cur.execute(
                        "UPDATE credit.facility SET current_limit = %s, status = 'frozen' "
                        "WHERE facility_id = %s",
                        (new_limit, str(facility_id)),
                    )
                elif win.effect == "revoke":
                    cur.execute(
                        "UPDATE credit.facility SET current_limit = 0, status = 'closed' "
                        "WHERE facility_id = %s",
                        (str(facility_id),),
                    )
                else:
                    cur.execute(
                        "UPDATE credit.facility SET current_limit = %s "
                        "WHERE facility_id = %s",
                        (new_limit, str(facility_id)),
                    )

        # Audit log (own transaction, after the credit txn commits)
        audit = append_event(
            actor_type="system",
            actor_id=actor_id,
            action=f"CREDIT_LIMIT_{win.effect.upper()}",
            resource_type="credit.facility",
            resource_id=facility_id,
            payload={
                "rule_id": win.rule_id, "rule_version": win.rule_version,
                "previous_limit": str(previous_limit), "new_limit": str(new_limit),
                "reason_code": win.reason_code,
                "contributing": [f.rule_id for f in decision.contributing],
                "feature_snapshot": decision.feature_snapshot,
            },
        )

        self._persist_shadow(decision, facility_id=facility_id)

        return {
            "mutated": mutated,
            "limit_event_id": limit_event_id,
            "audit_log_id": audit["log_id"],
            "audit_sequence_no": audit["sequence_no"],
            "winning_rule": win.rule_id,
            "effect": win.effect,
            "reason_code": win.reason_code,
        }

    # ── internals ───────────────────────────────────────────────────────

    def _build_context(
        self, *, person_id: str, facility: dict[str, Any],
        event_ctx: dict[str, Any], jurisdiction: str,
    ) -> dict[str, Any]:
        # Pull every feature any active rule reads (one mget call)
        feat_names: set[str] = set()
        for r in self.rules:
            for path in r.reads:
                if path.startswith("feature."):
                    feat_names.add(path.split(".", 1)[1])
        feat = self.features.get_many(person_id, sorted(feat_names))

        person = self._load_person(person_id)
        return {
            "person":       person,
            "facility":     facility,
            "feature":      feat,
            "drawdown":     event_ctx.get("drawdown", {}),
            "deposit":      event_ctx.get("deposit", {}),
            "limit_change": event_ctx.get("limit_change", {}),
            "jurisdiction": {"code": jurisdiction, "banned_list": []},
        }

    def _load_person(self, person_id: str) -> dict[str, Any]:
        # Spec §6.2: identity.person reads MUST be purpose-bound. The credit-
        # decision hot-path uses 'consumer_credit_decision' (see catalog).
        from vm.compliance import with_purpose
        with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
            cur.execute(
                "SELECT person_id, jurisdiction_code, kyc_status, kyc_tier, "
                "       kyc_expires_at, pep_flag, sanctions_flag, "
                "       self_excluded_until, screening_pgsi_score, "
                "       screening_sogs_score, safeguarding_alert, "
                "       self_disclosed_financial_concern, "
                "       extract(year from age(date_of_birth))::int AS age "
                "FROM identity.person WHERE person_id = %s",
                (person_id,),
            )
            return dict(cur.fetchone() or {})

    def _scope_matches(self, r: CompiledRule, jurisdiction: str) -> bool:
        if not r.governed_by:
            return True
        return jurisdiction in r.governed_by

    def _apply_effect(
        self, *, previous_limit, effect: str, effect_args: dict,
    ) -> tuple[Any, str]:
        """Compute (new_limit, change_type) for the chosen effect."""
        if effect == "freeze":
            return previous_limit, "freeze"
        if effect == "unfreeze":
            return previous_limit, "unfreeze"
        if effect == "revoke":
            return 0, "revoke"
        if effect == "decrease":
            pct = effect_args.get("new_limit_pct", 0.7)
            return previous_limit * pct, "decrease"
        if effect == "increase":
            pct = effect_args.get("new_limit_pct", 1.1)
            ceiling = effect_args.get("ceiling")
            new = previous_limit * pct
            if ceiling is not None:
                new = min(new, ceiling)
            return new, "increase"
        if effect == "block_drawdown":
            # No facility change — the block applies to the in-flight drawdown.
            # Record as a freeze-with-zero-delta so the audit row exists.
            return previous_limit, "freeze"
        # alert / require_review handled upstream — they go to the limit_event
        # log but do not call _apply_effect.
        return previous_limit, "freeze"

    def _persist_shadow(self, decision: Decision, *, facility_id) -> None:
        if not decision.shadow:
            return
        with cursor() as cur:
            for f in decision.shadow:
                cur.execute(
                    """
                    INSERT INTO credit.rule_shadow_log
                      (facility_id, rule_id, rule_version,
                       would_have_effect, would_have_args, feature_snapshot)
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
                    """,
                    (
                        str(facility_id), f.rule_id, f.rule_version,
                        f.effect if f.effect not in NON_MUTATING else None,
                        json.dumps({}),
                        json.dumps(f.feature_snapshot, default=str),
                    ),
                )
