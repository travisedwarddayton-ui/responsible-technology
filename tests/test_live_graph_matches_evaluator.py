"""ADR-015 differential corpus — the LIVE graph MUST agree with the
flat-Python Evaluator on every input until the flip-the-hot-path
commit (C12+).

The graph currently delegates to Evaluator internally, so this is a
structural agreement test. Once individual nodes are rewritten to NOT
delegate (compiled artifact path), this corpus becomes the gate that
catches the first regression.

A new test case here = a new property of the decision contract we
won't accidentally drop.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from decimal import Decimal
from typing import Iterator

import psycopg
import pytest
from psycopg.rows import dict_row

from scripts.forget_person import forget
from scripts.provision_person import provision
from vm.db import scoped_dsn
from vm.decisions.decide import _get_singleton_evaluator, get_decide_graph
from vm.router import PersonRouter
from vm.router.person_router import _person_dsn_for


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


# ── Corpus ─────────────────────────────────────────────────────────────


# Each (label, current_limit, drawdown_amount, expected_decision) row
# captures one property the contract preserves. Drawdowns aren't the
# only knob the rules engine reads — feature snapshot via DragonflyDB
# is the other — but the corpus is large enough to catch the obvious
# class of regressions until we have a fixture for the feature store.
CORPUS = [
    # (label,                 limit,   amount, jurisdiction)
    ("small_amount_clean",    1000.0,    10.0, "US-NJ"),
    ("large_amount_clean",    5000.0,   100.0, "US-NJ"),
    ("micro_amount",          1000.0,     1.0, "US-NJ"),
    ("matches_limit",         1000.0,  1000.0, "US-NJ"),
    ("pr_jurisdiction",       1000.0,    50.0, "US-PR"),
    ("ca_jurisdiction",       1000.0,    50.0, "US-CA"),
]


# ── Fixture: one provisioned person reused across the corpus ───────────


@pytest.fixture(scope="module")
def fixture_person() -> Iterator[dict]:
    person_id  = uuid.uuid4()
    facility_id = uuid.uuid4()

    summary = provision(person_id)
    dbname = summary["dbname"]
    # Seed as `vm` (SUPERUSER) so the FORCE-RLS policy on identity.person
    # doesn't bite the fixture itself. The runtime path uses vm_app and
    # the with_purpose() guard; tests aren't exercising that here.
    seed_dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"

    # Seed identity.person + credit.facility inside the per-person DB
    with psycopg.connect(seed_dsn, autocommit=False) as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Corpus', 'Test', '1990-01-01', 'corpus-hash', "
            "        'US', 'US-NJ', 'verified')",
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

    # The runtime (Evaluator + LIVE graph) needs vm_app creds for the
    # downstream cursor() calls — that's what production uses. We
    # construct the runtime DSN here and pass it through to the tests.
    person_dsn = _person_dsn_for(dbname)
    try:
        yield {
            "person_id":   person_id,
            "facility_id": facility_id,
            "dbname":      dbname,
            "person_dsn":  person_dsn,
            "seed_dsn":    seed_dsn,
        }
    finally:
        try:
            forget(person_id)
        except ValueError:
            pass


# ── Helpers ────────────────────────────────────────────────────────────


def _set_facility_limit(person_dsn: str, facility_id: uuid.UUID, limit: float) -> None:
    """Reset the facility's current_limit + available_credit for a
    deterministic corpus run."""
    with psycopg.connect(person_dsn, autocommit=False) as c, c.cursor() as cur:
        cur.execute(
            "UPDATE credit.facility SET current_limit = %s, available_credit = %s, "
            "  outstanding_balance = 0, utilisation_pct = 0, status = 'active' "
            "WHERE facility_id = %s",
            (limit, limit, str(facility_id)),
        )
        c.commit()


def _normalise_decision(decision: str) -> str:
    """All three response strings collapse to themselves; here for
    forward-compat if we ever add another state."""
    assert decision in {"AUTHORISE", "DECLINE", "DECLINE_WITH_REASON"}, decision
    return decision


# ── The differential ──────────────────────────────────────────────────


@pytest.mark.parametrize("label,limit,amount,jurisdiction", CORPUS)
def test_live_graph_matches_evaluator(
    fixture_person, label, limit, amount, jurisdiction
) -> None:
    """For every (limit, amount, jurisdiction) in the corpus, the LIVE
    LangGraph and the flat Evaluator must produce the same decision +
    winning rule id."""
    _set_facility_limit(fixture_person["person_dsn"],
                        fixture_person["facility_id"], limit)

    # 1 ── Run the legacy path
    with scoped_dsn(fixture_person["person_dsn"]):
        ev = _get_singleton_evaluator()
        with psycopg.connect(fixture_person["person_dsn"],
                             row_factory=dict_row) as c, c.cursor() as cur:
            cur.execute(
                "SELECT facility_id, current_limit, available_credit, "
                "       outstanding_balance, utilisation_pct, "
                "       affordability_score, status, currency "
                "FROM credit.facility WHERE facility_id = %s",
                (str(fixture_person["facility_id"]),),
            )
            facility = dict(cur.fetchone())
        legacy_dec = ev.decide(
            person_id=str(fixture_person["person_id"]),
            facility=facility,
            event_ctx={"drawdown": {"amount": float(amount)}},
            jurisdiction=jurisdiction,
        )
        legacy_winner_id = legacy_dec.winning.rule_id if legacy_dec.winning else None
        legacy_effect    = legacy_dec.winning.effect  if legacy_dec.winning else None

    # 2 ── Run the LIVE graph in simulate mode (no commit; just decide)
    with scoped_dsn(fixture_person["person_dsn"]):
        final = dict(get_decide_graph().invoke({
            "person_id":    str(fixture_person["person_id"]),
            "facility_id":  str(fixture_person["facility_id"]),
            "event_ctx":    {"drawdown": {"amount": float(amount)}},
            "jurisdiction": jurisdiction,
            "actor_id":     "differential-corpus",
            "simulate":     True,
        }))

    live_winner_id = (final.get("winning_rule") or {}).get("rule_id")
    live_effect    = (final.get("winning_rule") or {}).get("effect")
    live_decision  = _normalise_decision(final.get("decision", "AUTHORISE"))

    # 3 ── Agreement assertions
    assert live_winner_id == legacy_winner_id, (
        f"[{label}] winner-id mismatch: live={live_winner_id} legacy={legacy_winner_id}"
    )
    assert live_effect == legacy_effect, (
        f"[{label}] effect mismatch: live={live_effect} legacy={legacy_effect}"
    )

    # 4 ── Decision-state mapping per ADR-016
    if legacy_dec.winning and legacy_effect in ("block_drawdown", "freeze", "revoke"):
        assert live_decision == "DECLINE", f"[{label}] expected DECLINE; got {live_decision}"
    elif legacy_dec.winning and legacy_effect in ("alert", "require_review", "decrease"):
        assert live_decision == "DECLINE_WITH_REASON", f"[{label}] expected DECLINE_WITH_REASON"
    else:
        assert live_decision == "AUTHORISE", f"[{label}] expected AUTHORISE"


# ── Artifact properties ────────────────────────────────────────────────


def test_compiled_artifact_id_is_stable_across_calls(fixture_person) -> None:
    """The compiled_artifact_id is content-addressed over the rule set,
    so two invocations against the same rule set must produce the same id."""
    _set_facility_limit(fixture_person["person_dsn"],
                        fixture_person["facility_id"], 1000.0)

    base_input = {
        "person_id":   str(fixture_person["person_id"]),
        "facility_id": str(fixture_person["facility_id"]),
        "event_ctx":   {"drawdown": {"amount": 50.0}},
        "actor_id":    "artifact-test",
        "simulate":    True,
    }

    with scoped_dsn(fixture_person["person_dsn"]):
        a = dict(get_decide_graph().invoke(base_input))
        b = dict(get_decide_graph().invoke(base_input))

    assert a["compiled_artifact_id"] == b["compiled_artifact_id"], (
        "compiled_artifact_id must be deterministic over a fixed rule set"
    )
    assert a["rule_versions_hash"] == b["rule_versions_hash"]
    assert len(a["compiled_artifact_id"]) > 0


def test_simulate_does_not_write_limit_event(fixture_person) -> None:
    """The simulate path is allowed to read state but MUST NOT write
    any row to credit.limit_event. That's the load-bearing property
    that lets analysts probe rules without affecting the audit trail."""
    _set_facility_limit(fixture_person["person_dsn"],
                        fixture_person["facility_id"], 1000.0)

    # Count before
    with psycopg.connect(fixture_person["person_dsn"],
                         row_factory=dict_row) as c, c.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM credit.limit_event "
            "WHERE facility_id = %s",
            (str(fixture_person["facility_id"]),),
        )
        before = cur.fetchone()["n"]

    with scoped_dsn(fixture_person["person_dsn"]):
        get_decide_graph().invoke({
            "person_id":    str(fixture_person["person_id"]),
            "facility_id":  str(fixture_person["facility_id"]),
            "event_ctx":    {"drawdown": {"amount": 50.0}},
            "actor_id":     "simulate-no-write-test",
            "simulate":     True,
        })

    with psycopg.connect(fixture_person["person_dsn"],
                         row_factory=dict_row) as c, c.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM credit.limit_event "
            "WHERE facility_id = %s",
            (str(fixture_person["facility_id"]),),
        )
        after = cur.fetchone()["n"]

    assert after == before, (
        f"simulate=True wrote a limit_event row: before={before} after={after}"
    )
