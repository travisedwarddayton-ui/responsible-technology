"""Effect nodes — what the governor DOES after it has decided.

Five nodes:
    compute_effects    — pure: project the decision into a list of typed
                          effects (no writes; just planning).
    render_disclosure  — pure: ECOA Reg B notice text (DECLINE branches).
    emit_audit_trail   — write the audit.event_log hash-chained row.
    commit_effects     — write credit.limit_event + credit.facility
                          mutations + the patch onto the just-written row;
                          gated by `state.effect_mode == 'live'`.
    propagate          — stub for Phase D (C19). Currently a no-op that
                          records the planned-broadcast set for visibility
                          in the state trace.

Trust contract: emit_audit_trail and commit_effects each own ONE
psycopg transaction. The hash-chained audit row anchors the durability
of the decision; the facility mutation rides its own tx. A regulator
querying any decision sees the audit row first; if commit_effects
failed, the audit row says so and credit.facility stayed at the
pre-decision state.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any
from uuid import uuid4

from vm.audit import append_event
from vm.db import cursor
from vm.governor.state import GovernorState

log = logging.getLogger("vm.governor.effects")


# Effects that DO NOT mutate the facility row — they record but the
# numbers stay. Matches vm.evaluator.NON_MUTATING.
_NON_MUTATING = frozenset({"alert", "require_review"})


# ── 1. compute_effects ─────────────────────────────────────────────────


def _apply_effect_to_limit(
    *, previous_limit: Any, effect: str, effect_args: dict,
) -> tuple[Any, str]:
    """Compute `(new_limit, change_type)` for a winning effect.

    Independent re-implementation of vm.evaluator.engine._apply_effect.
    Same semantics; if these drift, the differential corpus catches it."""
    if effect == "freeze":
        return previous_limit, "freeze"
    if effect == "unfreeze":
        return previous_limit, "unfreeze"
    if effect == "revoke":
        return 0, "revoke"
    if effect == "decrease":
        pct = effect_args.get("new_limit_pct", 0.7)
        return previous_limit * Decimal(str(pct)), "decrease"
    if effect == "increase":
        pct = effect_args.get("new_limit_pct", 1.1)
        ceiling = effect_args.get("ceiling")
        new = previous_limit * Decimal(str(pct))
        if ceiling is not None:
            new = min(new, Decimal(str(ceiling)))
        return new, "increase"
    if effect == "block_drawdown":
        # In-flight block; record without changing the limit.
        return previous_limit, "freeze"
    # alert / require_review: record but do not mutate.
    return previous_limit, effect


def compute_effects(state: GovernorState) -> GovernorState:
    """Project the decided outcome into a typed-effect plan.

    Pure — produces a list. No writes. commit_effects walks the list
    and materialises each. Dry-run leaves the plan populated but
    skips materialisation, so an analyst can inspect WHAT WOULD have
    been written without writing it."""
    winner = state.get("winning_rule") or {}
    facility = state.get("facility") or {}
    plan: list[dict[str, Any]] = []

    if not winner:
        # Clean AUTHORISE — no facility mutation, no limit_event row.
        # Shadow firings (if any) still need to be persisted by commit.
        if state.get("shadow_firings"):
            plan.append({"kind": "shadow_log"})
        return {"effects_planned": plan}

    effect = winner.get("effect", "")
    previous_limit = facility.get("current_limit", Decimal(0))
    if not isinstance(previous_limit, Decimal):
        previous_limit = Decimal(str(previous_limit))
    effect_args = winner.get("effect_args") or {}

    new_limit, change_type = _apply_effect_to_limit(
        previous_limit=previous_limit,
        effect=effect,
        effect_args=effect_args,
    )
    mutated = effect not in _NON_MUTATING

    # (a) Always write a limit_event row when a rule fires.
    plan.append({
        "kind":            "limit_event",
        "facility_id":     facility.get("facility_id"),
        "previous_limit":  previous_limit,
        "new_limit":       new_limit,
        "change_type":     change_type,
        "rule_id":         winner.get("rule_id"),
        "rule_version":    winner.get("rule_version"),
        "reason_code":     winner.get("reason_code"),
    })

    # (b) Facility mutation — only on mutating effects.
    if mutated:
        if effect == "freeze":
            plan.append({"kind": "facility_freeze",
                         "facility_id": facility.get("facility_id")})
        elif effect == "revoke":
            plan.append({"kind": "facility_revoke",
                         "facility_id": facility.get("facility_id")})
        else:
            plan.append({
                "kind":        "facility_limit",
                "facility_id": facility.get("facility_id"),
                "new_limit":   new_limit,
            })

    # (c) Shadow firings always logged independently.
    if state.get("shadow_firings"):
        plan.append({"kind": "shadow_log"})

    # (d) Broadcast: any limit-mutating effect fans out to bound operators.
    if mutated and state.get("bindings"):
        plan.append({
            "kind": "broadcast",
            "target_binding_ids": [b["binding_id"] for b in state["bindings"]],
            "topic": "limit_changed",
        })

    return {"effects_planned": plan}


# ── 2. render_disclosure ───────────────────────────────────────────────


def render_disclosure(state: GovernorState) -> GovernorState:
    """ECOA Reg B adverse-action notice text. Only on DECLINE branches.

    Lightweight v1 — produces a human-readable string from the
    winning rule's reason_code and description. The REPLAY graph
    (commit 3) renders the canonical regulator-facing notice; this
    string is what an operator can surface to the player in-flight.
    """
    if state.get("decision") == "AUTHORISE":
        return {"disclosure_text": None}
    winner = state.get("winning_rule") or {}
    rc = winner.get("reason_code") or "REGULATORY_ACTION"
    name = winner.get("rule_name") or "regulatory rule"
    text = (
        f"This transaction was declined under {name} "
        f"(reason code: {rc}). For details, contact your operator "
        f"and reference the audit trail at "
        f"/v1/decisions/<event_id>/explain."
    )
    return {"disclosure_text": text}


# ── 3. emit_audit_trail ────────────────────────────────────────────────


def emit_audit_trail(state: GovernorState) -> GovernorState:
    """Append one row to audit.event_log via the hash-chain primitive.

    Runs whether or not we're in dry-run mode? No — dry-run skips
    this. Reason: audit.event_log is the legal record-of-record;
    writing a row for a simulated decision would conflate analyst
    queries with actual events.
    """
    if state.get("effect_mode") == "dry-run":
        return {"audit_sequence_no": None}

    winner = state.get("winning_rule") or {}
    facility = state.get("facility") or {}
    if not winner:
        # Clean AUTHORISE — the i2c-side audit.i2c_webhook captures the
        # event; we don't double-log in audit.event_log for non-mutating
        # decisions. Matches vm.evaluator.commit's posture.
        return {"audit_sequence_no": None}

    action = f"CREDIT_LIMIT_{winner['effect'].upper()}"
    audit_row = append_event(
        actor_type="system",
        actor_id=state.get("actor_id") or "governor",
        action=action,
        resource_type="credit.facility",
        resource_id=facility.get("facility_id"),
        payload={
            "rule_id":      winner.get("rule_id"),
            "rule_version": winner.get("rule_version"),
            "reason_code":  winner.get("reason_code"),
            "decision":     state.get("decision"),
            "entry_type":   state.get("entry_type"),
            "artifact_id":  state.get("compiled_artifact_id"),
        },
    )
    return {"audit_sequence_no": audit_row.get("sequence_no")}


# ── 4. commit_effects ──────────────────────────────────────────────────


def commit_effects(state: GovernorState) -> GovernorState:
    """Walk effects_planned and materialise each. Dry-run = no writes.

    For C15 this implements limit_event + facility mutations + shadow
    logging. The broadcast effect is recorded in the plan but NOT
    materialised here (Phase D / C19 implements propagate as a
    separate node downstream).
    """
    if state.get("effect_mode") == "dry-run":
        return {"limit_event_id": None}

    plan = state.get("effects_planned") or []
    winner = state.get("winning_rule") or {}
    if not plan or not winner:
        # No-op path — shadow_log only, or pure AUTHORISE.
        # We don't materialise shadow_log inline here; the projector
        # will pick it up via the existing rule_shadow_log surface.
        return {"limit_event_id": None}

    limit_event_id: str | None = None

    with cursor() as cur:
        # The plan's first entry, when present, is the limit_event.
        for eff in plan:
            kind = eff["kind"]
            if kind == "limit_event":
                new_id = uuid4()
                cur.execute(
                    """
                    INSERT INTO credit.limit_event
                      (event_id, facility_id, previous_limit, new_limit, delta,
                       change_type, trigger_source, rule_id, rule_version,
                       actor_id, reason_code, contributing_rules,
                       feature_snapshot, effective_at,
                       rule_versions_hash, compiled_artifact_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s::jsonb, %s::jsonb, now(), %s, %s)
                    """,
                    (
                        str(new_id), str(eff["facility_id"]),
                        eff["previous_limit"], eff["new_limit"],
                        eff["new_limit"] - eff["previous_limit"],
                        eff["change_type"],
                        f"governor:{state.get('entry_type', 'unknown')}",
                        eff["rule_id"], eff["rule_version"],
                        state.get("actor_id") or "governor",
                        eff["reason_code"],
                        json.dumps([
                            {"id": f["rule_id"], "effect": f["effect"]}
                            for f in (state.get("tier1_firings") or []
                                      ) + (state.get("tier2_firings") or [])
                        ]),
                        json.dumps(_collect_feature_snapshot(state), default=str),
                        state.get("rule_versions_hash"),
                        state.get("compiled_artifact_id"),
                    ),
                )
                limit_event_id = str(new_id)

            elif kind == "facility_freeze":
                new_limit = next(
                    (e["new_limit"] for e in plan if e["kind"] == "limit_event"),
                    None,
                )
                cur.execute(
                    "UPDATE credit.facility SET current_limit = %s, "
                    "  status = 'frozen' WHERE facility_id = %s",
                    (new_limit, str(eff["facility_id"])),
                )

            elif kind == "facility_revoke":
                cur.execute(
                    "UPDATE credit.facility SET current_limit = 0, "
                    "  status = 'closed' WHERE facility_id = %s",
                    (str(eff["facility_id"]),),
                )

            elif kind == "facility_limit":
                cur.execute(
                    "UPDATE credit.facility SET current_limit = %s "
                    "WHERE facility_id = %s",
                    (eff["new_limit"], str(eff["facility_id"])),
                )

            elif kind in ("shadow_log", "broadcast"):
                # shadow_log: existing projector handles it from the
                # rule_shadow_log table — vm.evaluator-style. For C15
                # we don't double-write; future commit may bring the
                # shadow-log write under the governor too.
                # broadcast: Phase D / C19 implements the actual fan-out.
                continue

    return {"limit_event_id": limit_event_id}


def _collect_feature_snapshot(state: GovernorState) -> dict[str, Any]:
    """Flatten the per-firing feature snapshots into a single dict that
    the REPLAY graph can rehydrate."""
    snap: dict[str, Any] = {}
    for f in (state.get("tier1_firings") or []) + (state.get("tier2_firings") or []):
        for k, v in (f.get("feature_snapshot") or {}).items():
            snap[k] = v
    return snap


# ── 5. propagate ───────────────────────────────────────────────────────


def propagate(state: GovernorState) -> GovernorState:
    """Phase D stub — fan out the decision to bound operators.

    For C15 this is a no-op that records the PLANNED broadcast in
    state.broadcast_attempts so the state trace shows what WOULD
    happen. Phase D (C19) replaces this with real outbound HMAC-signed
    webhooks to every active binding's `api_endpoint`.
    """
    plan = state.get("effects_planned") or []
    broadcast_eff = next(
        (e for e in plan if e["kind"] == "broadcast"),
        None,
    )
    if not broadcast_eff or state.get("effect_mode") == "dry-run":
        return {"broadcast_attempts": []}

    attempts = [
        {
            "binding_id":    b["binding_id"],
            "operator_id":   b["operator_id"],
            "operator_name": b.get("operator_name"),
            "api_endpoint":  b.get("api_endpoint"),
            "topic":         broadcast_eff["topic"],
            "status":        "planned",  # C19 flips this to delivered/failed
        }
        for b in (state.get("bindings") or [])
        if str(b["binding_id"]) in {
            str(bid) for bid in broadcast_eff["target_binding_ids"]
        }
    ]
    return {"broadcast_attempts": attempts}
