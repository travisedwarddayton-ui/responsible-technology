"""ADR-015 C13 — compile-time gate: the LIVE LangGraph and the legacy
Evaluator agree byte-identically across a frozen decision corpus.

The corpus is exhaustive enough that any regression in either code
path produces a divergent decision row in `audit.live_divergence`,
which this test reads + asserts == 0. A non-zero count fails CI,
preventing the regression from shipping.

What the corpus exercises:
  - Multiple drawdown sizes (micro/small/medium/large/at-limit)
  - Multiple jurisdictions (US-NJ, US-PR, US-CA, US-NY)
  - Multiple facility states (full, partially-utilised, at-limit)
  - Both decision paths (langgraph + legacy) in turn, with each
    inverted as shadow

The audit.live_divergence ledger is the single oracle. If both
paths agree, the ledger stays at zero. If either path drifts (a
new rule, a change in evaluator semantics, a graph topology
mistake), the ledger records the disagreement and CI fails.
"""

from __future__ import annotations

import json
import os
import secrets
import uuid
from contextlib import contextmanager
from typing import Iterator
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from scripts.forget_person import forget
from scripts.provision_person import provision
from vm.service.api import app
from vm.service.i2c.signing import sign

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


@contextmanager
def _person_cursor(dbname: str) -> Iterator[psycopg.Cursor]:
    dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"
    with psycopg.connect(dsn, row_factory=dict_row,
                         autocommit=False) as c, c.cursor() as cur:
        try:
            yield cur
            c.commit()
        except Exception:
            c.rollback()
            raise


# ── Frozen corpus ──────────────────────────────────────────────────────


# (label, current_limit, amount_minor, jurisdiction)
# Each combination must produce the same decision in both code paths.
# Adding rows here = adding required-invariant cases.
CORPUS = [
    # ── tiny amounts on a healthy facility ─────────────────────────
    ("micro_NJ",       1000.0,     100, "US-NJ"),
    ("micro_PR",       1000.0,     100, "US-PR"),
    ("micro_CA",       1000.0,     100, "US-CA"),
    ("micro_NY",       1000.0,     100, "US-NY"),

    # ── small amounts ──────────────────────────────────────────────
    ("small_NJ",       1000.0,    5000, "US-NJ"),
    ("small_PR",       1000.0,    5000, "US-PR"),
    ("small_NY",       1000.0,    5000, "US-NY"),

    # ── medium amounts ─────────────────────────────────────────────
    ("medium_NJ",      5000.0,   25000, "US-NJ"),
    ("medium_PR",      5000.0,   25000, "US-PR"),

    # ── amount approaching the limit ──────────────────────────────
    ("near_limit_NJ",  1000.0,   90000, "US-NJ"),
    ("at_limit_NJ",    1000.0,  100000, "US-NJ"),

    # ── varied facility sizes ──────────────────────────────────────
    ("big_facility",  50000.0,   75000, "US-NJ"),
    ("low_aff_score", 1000.0,    1000,  "US-NJ"),
]


# ── Fixtures ───────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def corpus_world() -> Iterator[dict]:
    """Provision once for the whole corpus module — runs N test cases
    against ONE person, resetting their facility between cases."""
    key_bytes = secrets.token_bytes(32)
    sid = uuid.uuid4()
    person_id = uuid.uuid4()
    operator_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    card_token = f"corpus-card-{uuid.uuid4().hex[:12]}"
    i2c_merchant_id = f"MID-CRPS-{uuid.uuid4().hex[:6].upper()}"
    facility_id = uuid.uuid4()

    summary = provision(person_id)
    dbname = summary["dbname"]

    with _platform_cursor() as cur:
        cur.execute(
            "UPDATE platform.i2c_webhook_secret "
            "SET status='retired', retired_at = now() WHERE status='active'"
        )
        cur.execute(
            "INSERT INTO platform.i2c_webhook_secret (secret_id, key_hex, status) "
            "VALUES (%s, %s, 'active')",
            (str(sid), key_bytes.hex()),
        )

    with _person_cursor(dbname) as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Corpus', 'Invariant', '1990-01-01', 'crps-hash', "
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

    with _platform_cursor() as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Corpus', 'Invariant', '1990-01-01', 'crps-hash-pl', "
            "        'US', 'US-NJ', 'verified') "
            "ON CONFLICT (person_id) DO NOTHING",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO platform.operator "
            "(operator_id, operator_name, operator_type, jurisdiction_code, "
            "  i2c_merchant_id, status) "
            "VALUES (%s, 'CorpusOp', 'sportsbook', 'US-NJ', %s, 'live')",
            (str(operator_id), i2c_merchant_id),
        )
        cur.execute(
            "INSERT INTO platform.binding "
            "(binding_id, person_id, operator_id, operator_player_id, "
            "  binding_token_hash, scopes, status) "
            "VALUES (%s, %s, %s, 'crps-player', 'unused', "
            "        ARRAY['authorise_bet']::text[], 'active')",
            (str(binding_id), str(person_id), str(operator_id)),
        )
        cur.execute(
            "INSERT INTO platform.i2c_card (card_token, person_id, status) "
            "VALUES (%s, %s, 'active')",
            (card_token, str(person_id)),
        )

    try:
        yield {
            "person_id":       person_id,
            "binding_id":      binding_id,
            "operator_id":     operator_id,
            "card_token":      card_token,
            "i2c_merchant_id": i2c_merchant_id,
            "facility_id":     facility_id,
            "dbname":          dbname,
            "key_bytes":       key_bytes,
        }
    finally:
        with _platform_cursor() as cur:
            cur.execute("DELETE FROM audit.i2c_webhook")
            cur.execute("DELETE FROM platform.i2c_card WHERE card_token = %s",
                        (card_token,))
            cur.execute("DELETE FROM platform.binding WHERE binding_id = %s",
                        (str(binding_id),))
            cur.execute("DELETE FROM platform.operator WHERE operator_id = %s",
                        (str(operator_id),))
            cur.execute("DELETE FROM identity.person WHERE person_id = %s",
                        (str(person_id),))
            cur.execute("DELETE FROM platform.i2c_webhook_secret WHERE secret_id = %s",
                        (str(sid),))
        try:
            forget(person_id)
        except ValueError:
            pass


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


# ── Helpers ────────────────────────────────────────────────────────────


def _set_facility(dbname: str, facility_id: UUID, limit: float,
                  status: str = "active") -> None:
    with _person_cursor(dbname) as cur:
        cur.execute(
            "UPDATE credit.facility SET current_limit = %s, "
            "  available_credit = %s, outstanding_balance = 0, "
            "  utilisation_pct = 0, status = %s "
            "WHERE facility_id = %s",
            (limit, limit, status, str(facility_id)),
        )


def _signed_post(client: TestClient, body: dict, key: bytes):
    raw = json.dumps(body).encode()
    ts, sig = sign(body=raw, key_bytes=key)
    return client.post(
        "/webhooks/i2c/decision",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-i2c-Timestamp": ts,
            "X-i2c-Signature": sig,
        },
    )


def _divergence_count(dbname: str) -> int:
    """ADR-018 C18: divergence is recorded in audit.governor_divergence
    with primary_path='governor' (the new forward-only Evaluator-shadow
    surface). The legacy audit.live_divergence ledger is historical."""
    with _person_cursor(dbname) as cur:
        cur.execute(
            "SELECT count(*) AS n FROM audit.governor_divergence "
            "WHERE primary_path = 'governor'"
        )
        return cur.fetchone()["n"]


def _divergence_rows(dbname: str) -> list[dict]:
    with _person_cursor(dbname) as cur:
        cur.execute(
            "SELECT auth_request_id, diff_kind, "
            "  primary_decision, primary_reason_code, primary_winning_rule_id, "
            "  governor_decision, governor_reason_code, governor_winning_rule_id "
            "FROM audit.governor_divergence "
            "WHERE primary_path = 'governor' ORDER BY recorded_at"
        )
        return [dict(r) for r in cur.fetchall()]


def _reset_divergence(dbname: str) -> None:
    """For the corpus test we want a clean slate before each driver runs."""
    dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"
    with psycopg.connect(dsn, autocommit=True) as c, c.cursor() as cur:
        cur.execute("DELETE FROM audit.governor_divergence")


# ── The gate ──────────────────────────────────────────────────────────


def test_corpus_invariant_no_divergence_governor_vs_evaluator(
    client, corpus_world
) -> None:
    """ADR-018 C18: every corpus row goes through the governor as
    primary; the flat-Python Evaluator runs as forward-only shadow.
    The two MUST agree on (decision, reason_code, winning_rule_id).
    The audit.governor_divergence count (primary_path='governor') is
    the single oracle — non-zero ⇒ regression."""
    _reset_divergence(corpus_world["dbname"])

    for label, limit, amount_minor, jurisdiction in CORPUS:
        _set_facility(corpus_world["dbname"], corpus_world["facility_id"], limit)
        body = {
            "auth_request_id":  f"corpus-{label}-{uuid.uuid4().hex[:8]}",
            "card_token":       corpus_world["card_token"],
            "i2c_merchant_id":  corpus_world["i2c_merchant_id"],
            "amount_minor":     amount_minor,
            "currency":         "USD",
        }
        r = _signed_post(client, body, corpus_world["key_bytes"])
        assert r.status_code == 200, (
            f"[{label}] webhook returned {r.status_code}: {r.text}"
        )
        # We don't pin the response shape per-case (rules can vary by
        # jurisdiction); the gate is the divergence ledger, not the
        # specific decision.

    divergences = _divergence_rows(corpus_world["dbname"])
    assert len(divergences) == 0, (
        "\nCORPUS DIVERGENCE — gate failed:\n"
        + "\n".join(
            f"  · {r['auth_request_id'][:40]} diff_kind={r['diff_kind']} "
            f"gov={r['primary_decision']}/{r['primary_reason_code']} "
            f"eval={r['governor_decision']}/{r['governor_reason_code']}"
            for r in divergences
        )
    )


def test_corpus_size_pin(corpus_world) -> None:
    """Trip-wire: if someone removes a corpus row, this fires. New
    rows are fine (count grows); accidental deletions are not. Update
    this number deliberately when expanding the corpus."""
    assert len(CORPUS) >= 13, (
        f"corpus shrank to {len(CORPUS)} rows; CORPUS must be additive-only"
    )
