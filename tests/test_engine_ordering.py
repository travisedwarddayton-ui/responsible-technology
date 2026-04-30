"""Spec §6.3 — welfare pre-empts commerce.

Tier 1 (hard prohibitions, AML/KYC, jurisdictional bans) MUST always
beat Tier 2 (behavioural / commercial). Within a tier, more-restrictive
effects win; within an effect, higher priority wins; ties broken by
lex-order on rule_id (replay-stable).

These properties are load-bearing — break them and welfare rules can
silently lose to commercial rules. We test them at the unit level so
a refactor of `_resolve_winner` is caught immediately.
"""
from __future__ import annotations

import random

import pytest

from vm.evaluator.engine import EFFECT_ORDER, RuleFiring, _resolve_winner


def _firing(rule_id: str, *, tier: int, effect: str, priority: int = 0) -> RuleFiring:
    return RuleFiring(
        rule_id=rule_id,
        rule_name=f"rule-{rule_id}",
        rule_version=1,
        tier=tier,
        effect=effect,
        priority=priority,
        status="active",
        reason_code=None,
        cites=(),
        threshold_provenance="test",
        feature_snapshot={},
    )


# §6.3 ordering — Tier 1 absolutely pre-empts Tier 2 ───────────────────────

def test_tier1_alert_beats_tier2_revoke():
    """Even the *weakest* Tier 1 effect must beat the *strongest* Tier 2 effect."""
    firings = [
        _firing("R-T1-WEAK", tier=1, effect="alert", priority=0),
        _firing("R-T2-STRONG", tier=2, effect="revoke", priority=999),
    ]
    winner = _resolve_winner(firings)
    assert winner is not None
    assert winner.tier == 1
    assert winner.rule_id == "R-T1-WEAK"


def test_no_tier1_falls_back_to_tier2_pool():
    firings = [
        _firing("R-T2-A", tier=2, effect="alert", priority=10),
        _firing("R-T2-B", tier=2, effect="freeze", priority=5),
    ]
    winner = _resolve_winner(firings)
    assert winner is not None
    assert winner.rule_id == "R-T2-B"  # freeze > alert


def test_empty_firings_returns_none():
    assert _resolve_winner([]) is None


@pytest.mark.parametrize("seed", range(50))
def test_property_tier1_always_wins_when_present(seed: int):
    """For any mix containing ≥1 Tier 1 firing, the winner is Tier 1."""
    rng = random.Random(seed)
    n_t1 = rng.randint(1, 5)
    n_t2 = rng.randint(0, 8)
    firings: list[RuleFiring] = []
    for i in range(n_t1):
        firings.append(_firing(
            f"R-T1-{i:03d}",
            tier=1,
            effect=rng.choice(EFFECT_ORDER),
            priority=rng.randint(0, 1000),
        ))
    for i in range(n_t2):
        firings.append(_firing(
            f"R-T2-{i:03d}",
            tier=2,
            effect=rng.choice(EFFECT_ORDER),
            priority=rng.randint(0, 1000),
        ))
    rng.shuffle(firings)
    winner = _resolve_winner(firings)
    assert winner is not None, f"seed={seed}: expected a winner from {len(firings)} firings"
    assert winner.tier == 1, (
        f"seed={seed}: Tier 2 rule {winner.rule_id} ({winner.effect}, "
        f"priority={winner.priority}) won despite Tier 1 firings present — "
        "spec §6.3 violation."
    )


# Within-tier ordering: most-restrictive wins ──────────────────────────────

def test_revoke_beats_freeze_within_tier1():
    firings = [
        _firing("R-A", tier=1, effect="freeze", priority=100),
        _firing("R-B", tier=1, effect="revoke", priority=0),
    ]
    winner = _resolve_winner(firings)
    assert winner is not None
    assert winner.effect == "revoke"


def test_priority_breaks_restrictiveness_tie():
    firings = [
        _firing("R-LOW", tier=1, effect="block_drawdown", priority=10),
        _firing("R-HIGH", tier=1, effect="block_drawdown", priority=99),
    ]
    winner = _resolve_winner(firings)
    assert winner is not None
    assert winner.rule_id == "R-HIGH"


def test_lex_order_breaks_priority_tie():
    """Same tier, same effect, same priority → lex-sorted rule_id wins (replay-stable)."""
    firings = [
        _firing("R-ZZZ", tier=1, effect="alert", priority=5),
        _firing("R-AAA", tier=1, effect="alert", priority=5),
    ]
    winner = _resolve_winner(firings)
    assert winner is not None
    # max() with rule_id in the key picks the lexicographically largest
    assert winner.rule_id == "R-ZZZ"


# Effect ordering monotonicity ─────────────────────────────────────────────

def test_effect_order_is_monotonic_more_restrictive_last():
    """The EFFECT_ORDER list must end with the most restrictive effect."""
    assert EFFECT_ORDER[-1] == "revoke"
    assert EFFECT_ORDER[0] == "alert"
    # Sanity: every Tier-1 effect we use in production is in the list
    for effect in ("block_drawdown", "freeze", "revoke", "require_review"):
        assert effect in EFFECT_ORDER, f"missing {effect} from EFFECT_ORDER"
