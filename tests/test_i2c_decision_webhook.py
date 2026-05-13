"""End-to-end coverage for POST /webhooks/i2c/decision.

The fixture set provisions one Person, gives them a facility in
`vm_person_<uuid>`, registers the operator + i2c_merchant + i2c_card +
binding in `vm_platform`, then drives the FastAPI app via TestClient.

Trust contract is exercised against the real Postgres + FalkorDB + the
PersonRouter — no DB mocks. The handful of tests below cover the
behaviours that matter:

    - sig failure → 401 + audit row (and no decision)
    - unknown card → 200 + DECLINE + reason_code=CARD_UNKNOWN
    - clean AUTHORISE → 200 + approved_amount + vm_decision_id non-null
    - facility frozen → DECLINE + FACILITY_FROZEN
    - idempotency: same auth_request_id replays
    - person forgotten → DECLINE + PERSON_FORGOTTEN
    - body tampering → 401
"""

from __future__ import annotations

import json
import os
import secrets
import time
import uuid
from contextlib import contextmanager
from typing import Iterator
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from vm.service.api import app
from vm.service.i2c.signing import sign

PROVISIONER_DSN = os.getenv(
    "VM_PROVISIONER_DATABASE_URL",
    "postgresql://vm:vm@127.0.0.1:5432/postgres",
)
SU_PLATFORM_DSN = os.getenv(
    "VM_TEST_SUPERUSER_PLATFORM_DSN",
    "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
)


# ── DB helpers ─────────────────────────────────────────────────────────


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
def active_secret() -> Iterator[bytes]:
    """Install a known active HMAC secret for the duration of the test."""
    key_bytes = secrets.token_bytes(32)
    key_hex = key_bytes.hex()
    sid = uuid.uuid4()
    with _platform_cursor() as cur:
        cur.execute(
            "UPDATE platform.i2c_webhook_secret "
            "SET status='retired', retired_at = now() "
            "WHERE status='active'"
        )
        cur.execute(
            "INSERT INTO platform.i2c_webhook_secret (secret_id, key_hex, status) "
            "VALUES (%s, %s, 'active')",
            (str(sid), key_hex),
        )
    try:
        yield key_bytes
    finally:
        with _platform_cursor() as cur:
            cur.execute("DELETE FROM platform.i2c_webhook_secret WHERE secret_id = %s",
                        (str(sid),))


@pytest.fixture
def provisioned_world(active_secret) -> Iterator[dict]:
    """Spin up everything the webhook needs to issue a real AUTHORISE:

        - a Person provisioned (registry row + vm_person_<uuid>)
        - that person has a credit.facility (in their own DB)
        - an Operator with i2c_merchant_id in vm_platform
        - an i2c_card in vm_platform (token → person_id)
        - an active platform.binding (person + operator)

    Tears it all down on exit so re-runs don't drift."""
    from scripts.forget_person import forget
    from scripts.provision_person import provision

    person_id = uuid.uuid4()
    operator_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    card_token = f"i2c-card-{uuid.uuid4().hex[:12]}"
    i2c_merchant_id = f"MID-{uuid.uuid4().hex[:8].upper()}"
    facility_id = uuid.uuid4()

    # 1. Provision the per-person DB
    summary = provision(person_id)
    dbname = summary["dbname"]

    # 2. Seed identity.person + credit.facility inside the per-person DB
    with _person_cursor(dbname) as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Test', 'Person', '1990-01-01', 'test-hash', "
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

    # 3. Seed vm_platform: identity.person (FK for binding), operator,
    #    binding, i2c_card. Note: platform.binding has FK to identity.person
    #    in the same DB; we need the person row in vm_platform too.
    with _platform_cursor() as cur:
        cur.execute(
            "CREATE SCHEMA IF NOT EXISTS identity"
        )
        # Minimal identity.person row in vm_platform too, because
        # platform.binding FKs onto it.
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Test', 'Person', '1990-01-01', 'test-hash-pl', "
            "        'US', 'US-NJ', 'verified') "
            "ON CONFLICT (person_id) DO NOTHING",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO platform.operator "
            "(operator_id, operator_name, operator_type, jurisdiction_code, "
            "  i2c_merchant_id, status) "
            "VALUES (%s, 'TestOp', 'sportsbook', 'US-NJ', %s, 'live')",
            (str(operator_id), i2c_merchant_id),
        )
        cur.execute(
            "INSERT INTO platform.binding "
            "(binding_id, person_id, operator_id, operator_player_id, "
            "  binding_token_hash, scopes, status) "
            "VALUES (%s, %s, %s, 'test-player', 'unused', "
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
            "operator_id":     operator_id,
            "binding_id":      binding_id,
            "card_token":      card_token,
            "i2c_merchant_id": i2c_merchant_id,
            "facility_id":     facility_id,
            "dbname":          dbname,
            "key_bytes":       active_secret,
        }
    finally:
        # Scrub vm_platform rows first (FKs)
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
        # DROP DATABASE
        try:
            forget(person_id)
        except ValueError:
            pass


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


# ── Helpers ────────────────────────────────────────────────────────────


def _signed_post(client: TestClient, body: dict, key: bytes,
                 timestamp: int | None = None):
    raw = json.dumps(body).encode()
    ts, sig = sign(body=raw, key_bytes=key, timestamp=timestamp)
    return client.post(
        "/webhooks/i2c/decision",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-i2c-Timestamp": ts,
            "X-i2c-Signature": sig,
        },
    )


def _base_request(world: dict, **overrides) -> dict:
    body = {
        "auth_request_id": f"auth-{uuid.uuid4().hex[:12]}",
        "card_token":      world["card_token"],
        "i2c_merchant_id": world["i2c_merchant_id"],
        "amount_minor":    5000,        # $50.00
        "currency":        "USD",
        "mcc":             "7995",
    }
    body.update(overrides)
    return body


# ── Tests ──────────────────────────────────────────────────────────────


def test_clean_authorise_succeeds(client, provisioned_world) -> None:
    """End-to-end happy path: signed request, known card, known
    operator, healthy facility, no rules fire → AUTHORISE.

    A clean AUTHORISE does NOT write a credit.limit_event (no limit
    changed); the drawdown row is written when i2c sends the
    `transaction.posted` close-the-loop webhook (separate path).
    So vm_decision_id is correctly None here — the trail of WHAT
    happened lives in audit.i2c_webhook, not in credit.limit_event.
    """
    body = _base_request(provisioned_world)
    r = _signed_post(client, body, provisioned_world["key_bytes"])
    assert r.status_code == 200, r.text
    js = r.json()
    assert js["decision"] == "AUTHORISE"
    assert js["approved_amount_minor"] == 5000
    assert js["auth_request_id"] == body["auth_request_id"]
    assert js["replayed"] is False

    # The audit row IS in vm_platform.audit.i2c_webhook though
    with _platform_cursor() as cur:
        cur.execute(
            "SELECT decision, signature_verified, resolved_person_id "
            "FROM audit.i2c_webhook WHERE auth_request_id = %s",
            (body["auth_request_id"],),
        )
        row = cur.fetchone()
    assert row is not None
    assert row["decision"] == "AUTHORISE"
    assert row["signature_verified"] is True
    assert str(row["resolved_person_id"]) == str(provisioned_world["person_id"])


def test_bad_signature_returns_401_and_audits_failure(
    client, provisioned_world
) -> None:
    body = _base_request(provisioned_world)
    raw = json.dumps(body).encode()
    r = client.post(
        "/webhooks/i2c/decision",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-i2c-Timestamp": str(int(time.time())),
            "X-i2c-Signature": "sha256=" + "0" * 64,  # wrong
        },
    )
    assert r.status_code == 401, r.text

    # Verify audit row was written with signature_verified=False
    with _platform_cursor() as cur:
        cur.execute(
            "SELECT signature_verified, signature_failure, decision "
            "FROM audit.i2c_webhook WHERE auth_request_id = %s",
            (body["auth_request_id"],),
        )
        row = cur.fetchone()
    assert row is not None, "sig-failed request must still leave an audit row"
    assert row["signature_verified"] is False
    assert row["signature_failure"] == "mismatch"
    assert row["decision"] is None


def test_missing_headers_returns_401(client, provisioned_world) -> None:
    body = _base_request(provisioned_world)
    r = client.post("/webhooks/i2c/decision",
                    content=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 401


def test_unknown_card_returns_decline(client, provisioned_world) -> None:
    body = _base_request(provisioned_world,
                         card_token=f"i2c-unknown-{uuid.uuid4().hex[:8]}")
    r = _signed_post(client, body, provisioned_world["key_bytes"])
    assert r.status_code == 200
    js = r.json()
    assert js["decision"]    == "DECLINE"
    assert js["reason_code"] == "CARD_UNKNOWN"
    assert js["vm_decision_id"] is None  # no rules ran, no event_id


def test_unknown_merchant_returns_decline(client, provisioned_world) -> None:
    body = _base_request(provisioned_world,
                         i2c_merchant_id="MID-DOES-NOT-EXIST")
    r = _signed_post(client, body, provisioned_world["key_bytes"])
    js = r.json()
    assert js["decision"]    == "DECLINE"
    assert js["reason_code"] == "MERCHANT_UNKNOWN"


def test_facility_frozen_returns_decline(client, provisioned_world) -> None:
    """Operationally common path — facility frozen by an earlier rule
    or manual action."""
    with _person_cursor(provisioned_world["dbname"]) as cur:
        cur.execute(
            "UPDATE credit.facility SET status = 'frozen' WHERE person_id = %s",
            (str(provisioned_world["person_id"]),),
        )

    body = _base_request(provisioned_world)
    r = _signed_post(client, body, provisioned_world["key_bytes"])
    js = r.json()
    assert js["decision"]    == "DECLINE"
    assert js["reason_code"] == "FACILITY_FROZEN"


def test_forgotten_person_returns_decline(client, provisioned_world) -> None:
    """Right-to-delete already executed for this person — the resolver
    refuses before the router even gets the chance."""
    from scripts.forget_person import forget
    forget(provisioned_world["person_id"])

    body = _base_request(provisioned_world)
    r = _signed_post(client, body, provisioned_world["key_bytes"])
    js = r.json()
    assert js["decision"]    == "DECLINE"
    assert js["reason_code"] == "PERSON_FORGOTTEN"


def test_idempotency_retry_replays_prior_decision(
    client, provisioned_world
) -> None:
    """i2c sometimes retries an auth on transient network failure.
    Second call with the same auth_request_id must return the same
    decision without re-running the rules engine."""
    body = _base_request(provisioned_world)
    first = _signed_post(client, body, provisioned_world["key_bytes"]).json()
    assert first["decision"] == "AUTHORISE"
    assert first["replayed"] is False

    second = _signed_post(client, body, provisioned_world["key_bytes"]).json()
    assert second["decision"]      == first["decision"]
    assert second["vm_decision_id"] == first["vm_decision_id"]
    assert second["replayed"]      is True


def test_body_tampering_breaks_signature(client, provisioned_world) -> None:
    """Sign one body, send a different one — sig must fail. The whole
    HMAC scheme exists to make this property true."""
    real_body = _base_request(provisioned_world)
    raw_real = json.dumps(real_body).encode()
    ts, sig = sign(body=raw_real, key_bytes=provisioned_world["key_bytes"])

    tampered = dict(real_body)
    tampered["amount_minor"] = 99_999_999
    r = client.post(
        "/webhooks/i2c/decision",
        content=json.dumps(tampered).encode(),
        headers={
            "Content-Type": "application/json",
            "X-i2c-Timestamp": ts,
            "X-i2c-Signature": sig,
        },
    )
    assert r.status_code == 401
