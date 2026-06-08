"""Deterministic LIVE-mode nodes for `vm.decisions.decide` (ADR-015).

Each node is a pure function of `DecideState → DecideState` (LangGraph
contract). The trust-contract clauses bind here, not just on the
explain path:

    · No LLM call anywhere in this module. Tools that *could* call an
      LLM (the shadow agent layer, Phase 2) live outside this graph.
    · Every node is idempotent: re-running on the same state produces
      the same outputs, except for the SQL-side effects in
      `commit_decision`, which themselves are guarded by simulate.
    · The compiled artifact id is the same id the REPLAY graph looks
      up on `credit.limit_event.compiled_artifact_id`. That's what
      makes a byte-identical replay possible.

The runtime currently delegates the per-rule evaluation to the flat
Python `Evaluator` — the LangGraph is the structural skeleton. Future
commits can swap individual nodes for compiled / WASM / etc.
implementations without breaking the contract; the graph topology +
typed state are the stable seam.
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import hashlib
import logging
import uuid
from typing import Any
from uuid import UUID

from vm.db import cursor
from vm.decisions.errors import DecisionError
from vm.decisions.state import DecideState
from vm.evaluator import Evaluator
from vm.evaluator.engine import EFFECT_ORDER, NON_MUTATING

log = logging.getLogger("vm.decisions.live")

# Effects that map to the spec's three decision states per VM brief §3.
# ADR-016 pinned this wording — keep in lockstep with api.py + chat/tools.py.
_HARD_DECLINE_EFFECTS  = {"block_drawdown", "freeze", "revoke"}
_SOFT_SIGNAL_EFFECTS   = {"alert", "require_review", "decrease"}


# ── 1. load_facility ────────────────────────────────────────────────────


def load_facility(state: DecideState) -> DecideState:
    """Read the active `credit.facility` for the person, in whichever
    DB scope is currently active (ADR-017: per-person)."""
    person_id = state.get("person_id")
    if not person_id:
        raise DecisionError("load_facility: state.person_id is required")

    facility_id = state.get("facility_id")
    with cursor() as cur:
        if facility_id:
            cur.execute(
                "SELECT facility_id, person_id, current_limit, available_credit, "
                "       outstanding_balance, utilisation_pct, affordability_score, "
                "       status, currency "
                "FROM credit.facility WHERE facility_id = %s",
                (str(facility_id),),
            )
        else:
            cur.execute(
                "SELECT facility_id, person_id, current_limit, available_credit, "
                "       outstanding_balance, utilisation_pct, affordability_score, "
                "       status, currency "
                "FROM credit.facility WHERE person_id = %s "
                "  AND status NOT IN ('closed') "
                "ORDER BY originated_at DESC LIMIT 1",
                (str(person_id),),
            )
        row = cur.fetchone()

    if not row:
        raise DecisionError(
            f"load_facility: no active credit.facility for person {person_id}"
        )
    return {"facility": dict(row)}


# ── 2. compile_artifact ─────────────────────────────────────────────────


def _canonical_rule_hash(rules: list[Any]) -> str:
    """sha256 over (rule_id, rule_version, status), sorted lex by rule_id.

    The status is folded in because a Rule moving shadow→active changes
    the decision shape even if its content didn't change."""
    h = hashlib.sha256()
    for r in sorted(rules, key=lambda r: r.id):
        h.update(f"{r.id}|{r.version}|{r.status}\n".encode())
    return h.hexdigest()


def compile_artifact(state: DecideState) -> DecideState:
    """Materialise the compiled-rule artifact for this decision.

    For commit 10 the 'artifact' is the rules already loaded on the
    module-level `Evaluator`; we just compute its identifier so the
    REPLAY graph can verify byte-identical version. Future commits
    will compile the rule set into a WASM/eval-optimised form and
    cache it by id; for now this is the versioning seam.
    """
    # Grab the live rule set from the singleton Evaluator. We import
    # lazily so this module doesn't drag Evaluator into test contexts
    # that don't need it.
    from vm.decisions.decide import _get_singleton_evaluator
    evaluator = _get_singleton_evaluator()
    rules = list(evaluator.rules)

    rvh = _canonical_rule_hash(rules)
    # Artifact id is currently just the rvh prefixed for namespacing;
    # when we move to a cached compiled artifact this becomes a
    # content-addressable key.
    artifact_id = f"compiled-py-1:{rvh[:16]}"

    return {
        "applicable_rules":     [
            {"id": r.id, "version": r.version, "status": r.status,
             "tier": r.tier, "effect": r.effect, "priority": r.priority}
            for r in rules
        ],
        "rule_versions_hash":   rvh,
        "compiled_artifact_id": artifact_id,
    }


# ── 3. evaluate ─────────────────────────────────────────────────────────


def evaluate(state: DecideState) -> DecideState:
    """Run the deterministic Tier-1 + Tier-2 sweep. Delegates to the
    Python Evaluator for the per-rule predicate work; everything that
    matters for the trust contract (winner resolution, ordering, scope)
    is encapsulated there and already test-covered."""
    facility = state.get("facility")
    if not facility:
        raise DecisionError("evaluate: state.facility is required (call load_facility first)")

    from vm.decisions.decide import _get_singleton_evaluator
    evaluator = _get_singleton_evaluator()

    decision = evaluator.decide(
        person_id=state["person_id"],
        facility=facility,
        event_ctx=state.get("event_ctx") or {},
        jurisdiction=state.get("jurisdiction") or DEFAULT_JURISDICTION,
    )

    return {
        "tier1_firings": [f.__dict__ for f in decision.contributing if f.tier == 1],
        "tier2_firings": [f.__dict__ for f in decision.contributing if f.tier == 2],
        "shadow_firings": [f.__dict__ for f in decision.shadow],
        "winning_rule": decision.winning.__dict__ if decision.winning else {},
        "feature_snapshot": dict(decision.feature_snapshot or {}),
    }


# ── 4. derive_response ──────────────────────────────────────────────────


def derive_response(state: DecideState) -> DecideState:
    """Map the winning Rule's `effect` onto the spec's three decision
    states per VM brief §3 (ADR-016). No DB writes here."""
    winner = state.get("winning_rule") or {}
    if not winner:
        return {"decision": "AUTHORISE", "reason_code": None}

    effect = winner.get("effect", "")
    if effect in _HARD_DECLINE_EFFECTS:
        return {
            "decision":    "DECLINE",
            "reason_code": winner.get("reason_code"),
        }
    if effect in _SOFT_SIGNAL_EFFECTS:
        return {
            "decision":    "DECLINE_WITH_REASON",
            "reason_code": winner.get("reason_code"),
        }
    # increase / unfreeze etc. are limit-relaxing effects — still
    # authorise on this branch.
    return {"decision": "AUTHORISE", "reason_code": None}


# ── 5. commit_decision ──────────────────────────────────────────────────


def commit_decision(state: DecideState) -> DecideState:
    """Persist the decision: `credit.limit_event` row + `audit.event_log`
    row, in the same connection transaction (trust-contract clause 2).
    No-op when `state.simulate` is True.

    For clean AUTHORISE (no winning rule) we DON'T write a limit_event
    row — the spec's `credit.limit_event` is for limit CHANGES, not for
    every authorise. The drawdown row is the durable trail for an
    AUTHORISE, and that's written by the close-the-loop webhook
    (`/webhooks/i2c/transaction-posted`, commit 11+).
    """
    if state.get("simulate"):
        return {"limit_event_id": None}

    winner = state.get("winning_rule") or {}
    if not winner:
        # Clean AUTHORISE — record shadow firings if any, but no
        # limit_event row.
        from vm.decisions.decide import _get_singleton_evaluator
        ev = _get_singleton_evaluator()
        from vm.evaluator.engine import Decision, RuleFiring
        # Re-build a Decision struct for Evaluator.commit's shadow path.
        # (Evaluator.commit handles this branch as a no-op for
        # limit_event but still records shadow firings.)
        ev.commit(
            Decision(
                winning=None,
                contributing=tuple(),
                shadow=tuple(_firing_from_dict(f) for f in state.get("shadow_firings") or []),
                feature_snapshot=state.get("feature_snapshot") or {},
            ),
            facility_id=state["facility"]["facility_id"],
            actor_id=state.get("actor_id") or "live-graph",
        )
        return {"limit_event_id": None}

    # Winning rule fired — call Evaluator.commit. It writes
    # credit.limit_event + audit.event_log + updates credit.facility
    # for mutating effects. We then patch the just-written row with
    # the compilation artifact so the REPLAY graph can verify the
    # exact rule set used.
    from vm.decisions.decide import _get_singleton_evaluator
    ev = _get_singleton_evaluator()
    from vm.evaluator.engine import Decision

    contributing = [_firing_from_dict(f) for f in
                    (state.get("tier1_firings") or []) + (state.get("tier2_firings") or [])]
    decision_struct = Decision(
        winning=_firing_from_dict(winner),
        contributing=tuple(contributing),
        shadow=tuple(_firing_from_dict(f) for f in (state.get("shadow_firings") or [])),
        feature_snapshot=state.get("feature_snapshot") or {},
    )
    result = ev.commit(
        decision_struct,
        facility_id=state["facility"]["facility_id"],
        actor_id=state.get("actor_id") or "live-graph",
    )
    limit_event_id = result.get("limit_event_id")

    # Patch the just-written row with the compiled artifact identifier.
    # Same connection transaction-window — psycopg's autocommit=False
    # inside `cursor()` means this lands before any subsequent read.
    if limit_event_id:
        with cursor() as cur:
            cur.execute(
                "UPDATE credit.limit_event SET "
                "  rule_versions_hash   = %s, "
                "  compiled_artifact_id = %s "
                "WHERE event_id = %s",
                (state.get("rule_versions_hash"),
                 state.get("compiled_artifact_id"),
                 str(limit_event_id)),
            )

    return {"limit_event_id": str(limit_event_id) if limit_event_id else None}


def _firing_from_dict(d: dict[str, Any]):
    """Rehydrate a RuleFiring from its __dict__ form. Used when the
    state crosses the LangGraph boundary (TypedDict only carries dicts)."""
    from vm.evaluator.engine import RuleFiring
    # cites may have been list-coerced from tuple in TypedDict transit
    cites = d.get("cites") or ()
    if isinstance(cites, list):
        cites = tuple(cites)
    return RuleFiring(
        rule_id              = d["rule_id"],
        rule_name            = d.get("rule_name", ""),
        rule_version         = d.get("rule_version", 1),
        tier                 = d.get("tier", 2),
        effect               = d.get("effect", ""),
        priority             = d.get("priority", 0),
        status               = d.get("status", "active"),
        reason_code          = d.get("reason_code"),
        cites                = cites,
        threshold_provenance = d.get("threshold_provenance", ""),
        feature_snapshot     = d.get("feature_snapshot") or {},
    )


# ── 6. differential_check (shadow-mode, optional) ──────────────────────


def differential_check(state: DecideState) -> DecideState:
    """Run the legacy `Evaluator.decide()` side-by-side and record any
    disagreement on the `divergence` field.

    This is a no-op on the production hot path; the i2c webhook (C11+)
    runs the graph in shadow mode and reads this field. Kept here as a
    node so the topology stays open for the eventual flip-to-live.
    """
    # The Evaluator IS what we delegate to in `evaluate()` for now —
    # so by construction the live graph's output matches Evaluator's.
    # Once `evaluate()` is rewritten to NOT delegate (compiled
    # artifact path), this node becomes load-bearing.
    return {
        "divergence": {
            "agreed": True,
            "note": "live graph currently delegates to Evaluator; agreement is structural",
        }
    }
