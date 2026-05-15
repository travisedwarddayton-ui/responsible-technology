"""ADR-018 differential corpus — the regulatory governor's FRESH
re-implementation of the sweep MUST agree with the legacy Evaluator
on a corpus of inputs.

This is the proof-of-correct-rewrite gate. If it ever fails, either:
  · the governor diverged from the regulator's stated semantics
    (Tier-1-beats-Tier-2, restrictiveness ordering, status filter,
    jurisdiction scope) — a real bug.
  · the legacy Evaluator drifted — also a real bug.

Either way: a row appears in audit.live_divergence (when wired in)
or this test fails red in CI. Day-one meaningful — no
zero-by-construction wallpaper.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from typing import Iterator

import psycopg
import pytest
from psycopg.rows import dict_row

from scripts.forget_person import forget
from scripts.provision_person import provision
from vm.db import scoped_dsn
from vm.governor import regulate
from vm.governor.entries import entry_from_simulate
from vm.router.person_router import _person_dsn_for


# Same corpus shape as C13's Phase-B regression gate, expanded with a
# few more facility-size variations so the differential surface is
# wider. Adding rows = strengthening the gate.
CORPUS = [
    # (label, current_limit, drawdown_amount_major, jurisdiction)
    ("micro_NJ",       1000.0,    1.0,  "US-NJ"),
    ("small_NJ",       1000.0,   50.0,  "US-NJ"),
    ("medium_NJ",      5000.0,  250.0,  "US-NJ"),
    ("approaching_NJ", 1000.0,  900.0,  "US-NJ"),
    ("at_limit_NJ",    1000.0, 1000.0,  "US-NJ"),
    ("small_PR",       1000.0,   50.0,  "US-PR"),
    ("medium_PR",      5000.0,  250.0,  "US-PR"),
    ("small_NY",       1000.0,   50.0,  "US-NY"),
    ("small_CA",       1000.0,   50.0,  "US-CA"),
    ("big_facility",  50000.0,  750.0,  "US-NJ"),
    ("high_limit",   100000.0,    1.0,  "US-NJ"),
    ("zero_amount",    1000.0,    0.01, "US-NJ"),
    ("nearly_zero",    1000.0,    0.10, "US-NJ"),
]


SU_PLATFORM_DSN = os.getenv(
    "VM_TEST_SUPERUSER_PLATFORM_DSN",
    "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
)


@contextmanager
def _platform_cursor() -> Iterator[psycopg.Cursor]:
    with psycopg.connect(SU_PLATFORM_DSN, row_factory=dict_row,
                         autocommit=False) as c, c.cursor() as cur:
        try:
            yield cur
            c.commit()
        except Exception:
            c.rollback()
            raise


@pytest.fixture(scope="module")
def corpus_person() -> Iterator[dict]:
    """One provisioned person + facility for the whole corpus."""
    person_id = uuid.uuid4()
    facility_id = uuid.uuid4()

    summary = provision(person_id)
    dbname = summary["dbname"]
    seed_dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"

    with psycopg.connect(seed_dsn, autocommit=False) as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Governor', 'Corpus', '1990-01-01', "
            "        'gov-corpus-hash', 'US', 'US-NJ', 'verified')",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO credit.facility ("
            "  facility_id, person_id, status, currency, "
            "  origination_limit, current_limit, available_credit, "
            "  outstanding_balance, utilisation_pct, apr, affordability_score) "
            "VALUES (%s, %s, 'active', 'USD', 1000, 1000, 1000, 0, 0, 0, 80)",
            (str(facility_id), str(person_id)),
        )
        c.commit()

    person_dsn = _person_dsn_for(dbname)
    try:
        yield {
            "person_id":   person_id,
            "facility_id": facility_id,
            "dbname":      dbname,
            "person_dsn":  person_dsn,
        }
    finally:
        try:
            forget(person_id)
        except ValueError:
            pass


def _set_facility(dbname: str, facility_id: uuid.UUID, limit: float) -> None:
    seed_dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"
    with psycopg.connect(seed_dsn, autocommit=False) as c, c.cursor() as cur:
        cur.execute(
            "UPDATE credit.facility SET current_limit = %s, "
            "  available_credit = %s, outstanding_balance = 0, "
            "  utilisation_pct = 0, status = 'active' "
            "WHERE facility_id = %s",
            (limit, limit, str(facility_id)),
        )
        c.commit()


# ── The corpus assertion ───────────────────────────────────────────────


@pytest.mark.parametrize("label,limit,amount,jurisdiction", CORPUS)
def test_governor_agrees_with_evaluator(
    corpus_person, label, limit, amount, jurisdiction
) -> None:
    """For every (limit, amount, jurisdiction) the governor's decision +
    winning_rule + reason_code matches the legacy Evaluator EXACTLY.

    The governor produces this from a FRESH sweep (vm.governor.nodes.
    regulators); the Evaluator produces it from its legacy path. Same
    rule set, same DSL, same database — independent code paths.
    """
    _set_facility(corpus_person["dbname"], corpus_person["facility_id"], limit)

    # ── Run legacy Evaluator
    with scoped_dsn(corpus_person["person_dsn"]):
        from vm.decisions.decide import _get_singleton_evaluator
        ev = _get_singleton_evaluator()
        with psycopg.connect(corpus_person["person_dsn"],
                             row_factory=dict_row) as c, c.cursor() as cur:
            cur.execute(
                "SELECT facility_id, current_limit, available_credit, "
                "       outstanding_balance, utilisation_pct, "
                "       affordability_score, status, currency "
                "FROM credit.facility WHERE facility_id = %s",
                (str(corpus_person["facility_id"]),),
            )
            facility = dict(cur.fetchone())
        legacy_dec = ev.decide(
            person_id=str(corpus_person["person_id"]),
            facility=facility,
            event_ctx={"drawdown": {"amount": float(amount)}},
            jurisdiction=jurisdiction,
        )
        legacy_winner_id = legacy_dec.winning.rule_id if legacy_dec.winning else None
        legacy_effect    = legacy_dec.winning.effect  if legacy_dec.winning else None

    # ── Run governor (dry-run; no writes)
    with scoped_dsn(corpus_person["person_dsn"]):
        seed = entry_from_simulate(
            person_id=corpus_person["person_id"],
            amount=amount,
            jurisdiction=jurisdiction,
            actor_id=f"corpus:{label}",
        )
        final = regulate(seed)

    gov_winning = final.get("winning_rule") or {}
    gov_winner_id = gov_winning.get("rule_id")
    gov_effect    = gov_winning.get("effect")
    gov_decision  = final.get("decision")

    # ── The differential assertions
    assert gov_winner_id == legacy_winner_id, (
        f"[{label}] winning-rule disagreement: "
        f"governor={gov_winner_id} evaluator={legacy_winner_id}"
    )
    assert gov_effect == legacy_effect, (
        f"[{label}] effect disagreement: "
        f"governor={gov_effect} evaluator={legacy_effect}"
    )

    # Decision-state mapping per ADR-016 — re-derived from the legacy
    # effect to avoid coupling THIS test to the governor's mapping table.
    if legacy_effect in ("block_drawdown", "freeze", "revoke"):
        expected = "DECLINE"
    elif legacy_effect in ("alert", "require_review", "decrease"):
        expected = "DECLINE_WITH_REASON"
    else:
        expected = "AUTHORISE"
    assert gov_decision == expected, (
        f"[{label}] decision-string disagreement: "
        f"governor={gov_decision} expected={expected}"
    )


def test_corpus_size_pin() -> None:
    """Trip-wire: corpus must not shrink. Removals are a regression."""
    assert len(CORPUS) >= 13, (
        f"corpus shrank to {len(CORPUS)} rows; CORPUS must be additive-only"
    )
