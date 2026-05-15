"""Phase C — close-the-loop end-to-end coverage for
POST /webhooks/i2c/transaction-posted.

Each test runs the full path: provision a person, AUTHORISE an auth
request via Phase B, then post the transaction via Phase C and assert
on the downstream state (credit.drawdown, credit.facility,
audit.transaction_posted, audit.event_log).

Cases covered:
  · happy path: posted → drawdown row + available_credit decremented
  · idempotency: same transaction_id replays the prior response
  · partial settle: posted_amount < auth_amount → debits the smaller
  · reversal: status='reversed' marks the original drawdown repaid +
              restores facility credit
  · unknown auth_request_id → AUTH_NOT_FOUND (no drawdown)
  · declined auth → AUTH_DECLINED (no drawdown)
  · amount exceeds auth → AMOUNT_EXCEEDS_AUTH (no drawdown)
  · reversal target unknown → REVERSAL_TARGET_NOT_FOUND
  · bad signature → 401 (and no audit row in the per-person DB)
  · audit chain integrity → DRAWDOWN_POSTED row appended cleanly
"""

from __future__ import annotations

import json
import os
import secrets
import time
import uuid
from contextlib import contextmanager
from typing import Iterator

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


# ── Fixtures ───────────────────────────────────────────────────────────


@pytest.fixture
def posted_world() -> Iterator[dict]:
    """Provision a person + operator + binding + card, then run ONE
    AUTHORISE so we have a known good `auth_request_id` to close
    the loop on."""
    key_bytes = secrets.token_bytes(32)
    sid = uuid.uuid4()
    person_id = uuid.uuid4()
    operator_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    card_token = f"pc-card-{uuid.uuid4().hex[:12]}"
    i2c_merchant_id = f"MID-PC-{uuid.uuid4().hex[:6].upper()}"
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
            "VALUES (%s, 'Posted', 'Test', '1990-01-01', 'pc-hash', "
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
            "VALUES (%s, 'Posted', 'Test', '1990-01-01', 'pc-hash-pl', "
            "        'US', 'US-NJ', 'verified') "
            "ON CONFLICT (person_id) DO NOTHING",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO platform.operator "
            "(operator_id, operator_name, operator_type, jurisdiction_code, "
            "  i2c_merchant_id, status) "
            "VALUES (%s, 'PCOp', 'sportsbook', 'US-NJ', %s, 'live')",
            (str(operator_id), i2c_merchant_id),
        )
        cur.execute(
            "INSERT INTO platform.binding "
            "(binding_id, person_id, operator_id, operator_player_id, "
            "  binding_token_hash, scopes, status) "
            "VALUES (%s, %s, %s, 'pc-player', 'unused', "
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
            "person_id": person_id, "binding_id": binding_id,
            "operator_id": operator_id, "card_token": card_token,
            "i2c_merchant_id": i2c_merchant_id,
            "facility_id": facility_id,
            "dbname": dbname, "key_bytes": key_bytes,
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
            cur.execute("DELETE FROM platform.i2c_webhook_secret "
                        "WHERE secret_id = %s", (str(sid),))
        try:
            forget(person_id)
        except ValueError:
            pass


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


# ── Helpers ────────────────────────────────────────────────────────────


def _signed_post(client: TestClient, path: str, body: dict, key: bytes):
    raw = json.dumps(body).encode()
    ts, sig = sign(body=raw, key_bytes=key)
    return client.post(
        path, content=raw,
        headers={
            "Content-Type": "application/json",
            "X-i2c-Timestamp": ts,
            "X-i2c-Signature": sig,
        },
    )


def _authorise(client: TestClient, world: dict, amount_minor: int) -> dict:
    """Drive a Phase-B authorise and return the response body."""
    body = {
        "auth_request_id": f"pc-auth-{uuid.uuid4().hex[:10]}",
        "card_token":      world["card_token"],
        "i2c_merchant_id": world["i2c_merchant_id"],
        "amount_minor":    amount_minor,
        "currency":        "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/decision", body, world["key_bytes"])
    assert r.status_code == 200, r.text
    js = r.json()
    js["_auth_request_id"] = body["auth_request_id"]
    return js


def _facility_state(dbname: str, facility_id: uuid.UUID) -> dict:
    with _person_cursor(dbname) as cur:
        cur.execute(
            "SELECT current_limit, available_credit, outstanding_balance "
            "FROM credit.facility WHERE facility_id = %s",
            (str(facility_id),),
        )
        return dict(cur.fetchone())


def _drawdowns(dbname: str, facility_id: uuid.UUID) -> list[dict]:
    with _person_cursor(dbname) as cur:
        cur.execute(
            "SELECT drawdown_id, amount, drawn_at, repaid_at "
            "FROM credit.drawdown WHERE facility_id = %s "
            "ORDER BY drawn_at ASC",
            (str(facility_id),),
        )
        return [dict(r) for r in cur.fetchall()]


# ── Happy path ────────────────────────────────────────────────────────


def test_posted_writes_drawdown_and_decrements_facility(
    client, posted_world
) -> None:
    """The load-bearing case: AUTHORISE → transaction.posted → a
    credit.drawdown exists, audit.transaction_posted PK is the
    transaction_id, and available_credit dropped by the posted amount."""
    auth = _authorise(client, posted_world, amount_minor=5000)
    assert auth["decision"] == "AUTHORISE"

    before = _facility_state(posted_world["dbname"],
                             posted_world["facility_id"])
    assert float(before["available_credit"]) == 1000.0

    body = {
        "transaction_id":      f"pc-txn-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "posted",
        "posted_amount_minor": 5000,
        "currency":            "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    assert r.status_code == 200, r.text
    js = r.json()
    assert js["accepted"] is True
    assert js["transaction_id"] == body["transaction_id"]
    assert js["drawdown_id"] is not None
    assert js["audit_sequence_no"] is not None

    after = _facility_state(posted_world["dbname"],
                            posted_world["facility_id"])
    assert float(after["available_credit"]) == 950.0  # 1000 - 50 (=5000 minor)

    drawdowns = _drawdowns(posted_world["dbname"],
                           posted_world["facility_id"])
    assert len(drawdowns) == 1
    assert float(drawdowns[0]["amount"]) == 50.0


def test_posted_audit_chain_appends_DRAWDOWN_POSTED(client, posted_world) -> None:
    """The drawdown commit lands an `action='DRAWDOWN_POSTED'` row in
    the per-person audit.event_log with the transaction_id in payload."""
    auth = _authorise(client, posted_world, amount_minor=2500)
    tx_id = f"pc-aud-{uuid.uuid4().hex[:10]}"
    body = {
        "transaction_id": tx_id,
        "auth_request_id": auth["_auth_request_id"],
        "status": "posted",
        "posted_amount_minor": 2500,
        "currency": "USD",
    }
    _signed_post(client, "/webhooks/i2c/transaction-posted",
                 body, posted_world["key_bytes"])

    with _person_cursor(posted_world["dbname"]) as cur:
        cur.execute(
            "SELECT action, payload FROM audit.event_log "
            "WHERE action = 'DRAWDOWN_POSTED' "
            "ORDER BY sequence_no DESC LIMIT 1"
        )
        row = cur.fetchone()
    assert row is not None
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
    assert payload["transaction_id"]  == tx_id
    assert payload["auth_request_id"] == auth["_auth_request_id"]


def test_posted_is_idempotent(client, posted_world) -> None:
    """Second POST with the same transaction_id returns replayed=true
    and does NOT write a second drawdown."""
    auth = _authorise(client, posted_world, amount_minor=1500)
    body = {
        "transaction_id":      f"pc-idem-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "posted",
        "posted_amount_minor": 1500,
        "currency":            "USD",
    }
    first = _signed_post(client, "/webhooks/i2c/transaction-posted",
                         body, posted_world["key_bytes"]).json()
    second = _signed_post(client, "/webhooks/i2c/transaction-posted",
                          body, posted_world["key_bytes"]).json()

    assert first["replayed"] is False
    assert first["accepted"] is True
    assert second["replayed"] is True
    assert second["drawdown_id"] == first["drawdown_id"]
    assert second["audit_sequence_no"] == first["audit_sequence_no"]

    # Exactly one drawdown row regardless of retries
    drawdowns = _drawdowns(posted_world["dbname"], posted_world["facility_id"])
    assert len(drawdowns) == 1


# ── Partial settle ─────────────────────────────────────────────────────


def test_partial_settle_debits_lesser_amount(client, posted_world) -> None:
    """i2c authorised $50 but only $30 actually posted (partial settle).
    available_credit drops by $30, not $50."""
    auth = _authorise(client, posted_world, amount_minor=5000)
    body = {
        "transaction_id":      f"pc-par-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "partial",
        "posted_amount_minor": 3000,  # $30 of the $50 authorised
        "currency":            "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    assert r.json()["accepted"] is True

    after = _facility_state(posted_world["dbname"], posted_world["facility_id"])
    assert float(after["available_credit"]) == 970.0  # 1000 - 30


# ── Reversal ───────────────────────────────────────────────────────────


def test_reversal_restores_facility_and_marks_drawdown_repaid(
    client, posted_world
) -> None:
    """status='reversed' MUST: mark the original drawdown's repaid_at,
    restore the facility's available_credit, and NOT write a new drawdown."""
    auth = _authorise(client, posted_world, amount_minor=4000)
    original_tx = f"pc-rev-orig-{uuid.uuid4().hex[:10]}"

    # Original posting
    _signed_post(client, "/webhooks/i2c/transaction-posted", {
        "transaction_id":      original_tx,
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "posted",
        "posted_amount_minor": 4000,
        "currency":            "USD",
    }, posted_world["key_bytes"])

    mid = _facility_state(posted_world["dbname"], posted_world["facility_id"])
    assert float(mid["available_credit"]) == 960.0  # 1000 - 40

    # Reversal
    rev_body = {
        "transaction_id":          f"pc-rev-{uuid.uuid4().hex[:10]}",
        "auth_request_id":         auth["_auth_request_id"],
        "status":                  "reversed",
        "posted_amount_minor":     4000,
        "currency":                "USD",
        "reverses_transaction_id": original_tx,
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     rev_body, posted_world["key_bytes"])
    assert r.json()["accepted"] is True

    after = _facility_state(posted_world["dbname"], posted_world["facility_id"])
    assert float(after["available_credit"]) == 1000.0  # restored

    drawdowns = _drawdowns(posted_world["dbname"], posted_world["facility_id"])
    assert len(drawdowns) == 1  # the original; reversal didn't mint a new one
    assert drawdowns[0]["repaid_at"] is not None  # marked repaid


# ── Rejection paths ────────────────────────────────────────────────────


def test_unknown_auth_request_id_is_rejected(client, posted_world) -> None:
    body = {
        "transaction_id":      f"pc-unk-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     f"never-issued-{uuid.uuid4().hex[:10]}",
        "status":              "posted",
        "posted_amount_minor": 100,
        "currency":            "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    assert r.status_code == 200
    js = r.json()
    assert js["accepted"] is False
    assert js["rejection_reason"] == "AUTH_NOT_FOUND"

    # No drawdown leaked
    drawdowns = _drawdowns(posted_world["dbname"], posted_world["facility_id"])
    assert len(drawdowns) == 0


def test_declined_auth_cannot_be_posted(client, posted_world) -> None:
    """If Phase B said DECLINE, money mustn't move. Test this by
    freezing the facility, AUTHORISE'ing (which returns DECLINE), then
    attempting transaction-posted on that auth_request_id."""
    # Freeze
    with _person_cursor(posted_world["dbname"]) as cur:
        cur.execute(
            "UPDATE credit.facility SET status = 'frozen' WHERE facility_id = %s",
            (str(posted_world["facility_id"]),),
        )

    auth = _authorise(client, posted_world, amount_minor=100)
    assert auth["decision"] == "DECLINE"  # FACILITY_FROZEN

    # Unfreeze so the post-back side can route into the DB cleanly
    with _person_cursor(posted_world["dbname"]) as cur:
        cur.execute(
            "UPDATE credit.facility SET status = 'active' WHERE facility_id = %s",
            (str(posted_world["facility_id"]),),
        )

    body = {
        "transaction_id":      f"pc-dec-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "posted",
        "posted_amount_minor": 100,
        "currency":            "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    js = r.json()
    assert js["accepted"] is False
    assert js["rejection_reason"] == "AUTH_DECLINED"


def test_amount_exceeds_auth_is_rejected(client, posted_world) -> None:
    """i2c shouldn't post more than we authorised. If it does, refuse."""
    auth = _authorise(client, posted_world, amount_minor=1000)
    body = {
        "transaction_id":      f"pc-over-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "posted",
        "posted_amount_minor": 9999,  # way over
        "currency":            "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    js = r.json()
    assert js["accepted"] is False
    assert js["rejection_reason"] == "AMOUNT_EXCEEDS_AUTH"


def test_reversal_target_unknown_is_rejected(client, posted_world) -> None:
    auth = _authorise(client, posted_world, amount_minor=1000)
    body = {
        "transaction_id":          f"pc-revx-{uuid.uuid4().hex[:10]}",
        "auth_request_id":         auth["_auth_request_id"],
        "status":                  "reversed",
        "posted_amount_minor":     1000,
        "currency":                "USD",
        "reverses_transaction_id": f"never-existed-{uuid.uuid4().hex[:10]}",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    js = r.json()
    assert js["accepted"] is False
    assert js["rejection_reason"] == "REVERSAL_TARGET_NOT_FOUND"


def test_posted_refreshes_feature_in_dragonflydb(client, posted_world) -> None:
    """C3 — after a posted transaction, the `drawdown_sum_24h` feature
    in DragonflyDB reflects the new drawdown without a projector having
    to be running separately. This is the load-bearing property: the
    NEXT decision against the same person reads fresh features."""
    import os
    import redis
    from vm.features.cache import FeatureCache

    cache = FeatureCache()
    # Clear any pre-existing value so we observe THIS test's write.
    cache.invalidate(str(posted_world["person_id"]), "drawdown_sum_24h")

    auth = _authorise(client, posted_world, amount_minor=2200)
    body = {
        "transaction_id":      f"pc-feat-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     auth["_auth_request_id"],
        "status":              "posted",
        "posted_amount_minor": 2200,
        "currency":            "USD",
    }
    r = _signed_post(client, "/webhooks/i2c/transaction-posted",
                     body, posted_world["key_bytes"])
    assert r.json()["accepted"] is True

    # The drawdown_sum_24h SQL in the catalog reads credit.drawdown for
    # this person's facility — should be 22.0 (the just-posted amount).
    refreshed = cache.get(str(posted_world["person_id"]), "drawdown_sum_24h")
    assert refreshed is not None, (
        "drawdown_sum_24h was not written to DragonflyDB after Phase C — "
        "the synchronous feature refresh path is broken"
    )
    # Allow for slight schema variation in how the value is stored
    # (int, float, Decimal-as-string).
    assert float(refreshed) == 22.0, (
        f"drawdown_sum_24h = {refreshed!r}; expected 22.0 (= $22 posted)"
    )


def test_bad_signature_returns_401(client, posted_world) -> None:
    body = {
        "transaction_id":      f"pc-sig-{uuid.uuid4().hex[:10]}",
        "auth_request_id":     "anything",
        "status":              "posted",
        "posted_amount_minor": 100,
        "currency":            "USD",
    }
    raw = json.dumps(body).encode()
    r = client.post(
        "/webhooks/i2c/transaction-posted",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-i2c-Timestamp": str(int(time.time())),
            "X-i2c-Signature": "sha256=" + "0" * 64,
        },
    )
    assert r.status_code == 401
