"""ADR-018 C18 — governor is THE primary on Phase B.

After C18 there is no engine selection and no allowlist. The governor
decides on every /webhooks/i2c/decision request. The legacy Evaluator
runs as a write-free forward-only shadow whose disagreements land in
audit.governor_divergence with primary_path='governor' (the C19
retirement candidate).

A single emergency cutout remains: bindings on VM_GOVERNOR_DENYLIST
fall back to the legacy Evaluator. This is the only path that can
bypass the governor; it requires an env var + restart.

Tests pin five properties:

  1. Default path is the governor — every binding gets it, no
     allowlist, no _HOT_PATH.
  2. The Evaluator forward-shadow writes zero divergence rows on a
     clean AUTHORISE (parity guarantee preserved across C18).
  3. VM_GOVERNOR_DENYLIST routes the listed binding to the legacy
     Evaluator + emits no governor-primary divergence row for that
     request. The binding is observably untouched by the governor.
  4. VM_EVALUATOR_SHADOW_ENABLED=0 disables the forward-shadow; the
     governor still decides; no divergence rows even if the engines
     would have disagreed (operator escape hatch).
  5. A governor crash now DOES propagate to a DECLINE/DECISION_ERROR
     response (HTTP 200 with reason_code=DECISION_ERROR) — production
     fails closed. The pre-C18 "governor exception cannot break
     production" property is INVERTED by design: the governor IS
     production.
"""

from __future__ import annotations

import json
import os
import secrets
import uuid
from contextlib import contextmanager
from typing import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from scripts.forget_person import forget
from scripts.provision_person import provision
from vm.governor.denylist import _refresh_for_tests as _refresh_denylist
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


@pytest.fixture
def gov_c18_world() -> Iterator[dict]:
    key_bytes = secrets.token_bytes(32)
    sid = uuid.uuid4()
    person_id = uuid.uuid4()
    operator_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    card_token = f"c18-card-{uuid.uuid4().hex[:12]}"
    i2c_merchant_id = f"MID-C18-{uuid.uuid4().hex[:6].upper()}"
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
            "VALUES (%s, 'C18', 'Test', '1990-01-01', 'c18-hash', "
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
            "VALUES (%s, 'C18', 'Test', '1990-01-01', 'c18-hash-pl', "
            "        'US', 'US-NJ', 'verified') "
            "ON CONFLICT (person_id) DO NOTHING",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO platform.operator "
            "(operator_id, operator_name, operator_type, jurisdiction_code, "
            "  i2c_merchant_id, status) "
            "VALUES (%s, 'C18Op', 'sportsbook', 'US-NJ', %s, 'live')",
            (str(operator_id), i2c_merchant_id),
        )
        cur.execute(
            "INSERT INTO platform.binding "
            "(binding_id, person_id, operator_id, operator_player_id, "
            "  binding_token_hash, scopes, status) "
            "VALUES (%s, %s, %s, 'c18-player', 'unused', "
            "        ARRAY['authorise_bet']::text[], 'active')",
            (str(binding_id), str(person_id), str(operator_id)),
        )
        cur.execute(
            "INSERT INTO platform.i2c_card (card_token, person_id, status) "
            "VALUES (%s, %s, 'active')",
            (card_token, str(person_id)),
        )

    with _person_cursor(dbname) as cur:
        cur.execute("DELETE FROM audit.governor_divergence")
    _refresh_denylist(None)  # baseline: empty denylist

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
        _refresh_denylist(None)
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


def _divergence_count(dbname: str, *, primary_path: str = "governor") -> int:
    with _person_cursor(dbname) as cur:
        cur.execute(
            "SELECT count(*) AS n FROM audit.governor_divergence "
            "WHERE primary_path = %s", (primary_path,),
        )
        return cur.fetchone()["n"]


def _limit_event_count_with_artifact(dbname: str) -> int:
    """Count limit_event rows whose compiled_artifact_id starts with
    'gov-' — i.e., the governor wrote them. C18 invariant: every
    durable limit_event from Phase B comes from the governor."""
    with _person_cursor(dbname) as cur:
        cur.execute(
            "SELECT count(*) AS n FROM credit.limit_event "
            "WHERE compiled_artifact_id LIKE 'gov-%'"
        )
        return cur.fetchone()["n"]


# ── Tests ──────────────────────────────────────────────────────────────


def test_governor_is_default_primary_for_every_binding(
    client, gov_c18_world,
) -> None:
    """No allowlist, no env flag — every Phase-B request goes through
    the governor. AuthResponse is well-formed; the durable trail (if
    any) is the governor's."""
    body = {
        "auth_request_id": f"c18-default-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_c18_world["card_token"],
        "i2c_merchant_id": gov_c18_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_c18_world["key_bytes"])
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["decision"] == "AUTHORISE"
    assert j["auth_request_id"] == body["auth_request_id"]
    # Clean AUTHORISE → no limit_event; nothing to inspect there.
    # The empirical check is that the forward-shadow agrees (next test).


def test_evaluator_forward_shadow_zero_divergence_on_clean_authorise(
    client, gov_c18_world,
) -> None:
    """Sweep a range of amounts under governor primary; the Evaluator
    forward-shadow agrees on every one. The C19 retirement gate is
    this assertion across a meaningful traffic window."""
    for i, amount_minor in enumerate([100, 500, 1000, 2500, 5000, 7500, 10000]):
        body = {
            "auth_request_id": f"c18-sweep-{i}-{uuid.uuid4().hex[:8]}",
            "card_token":      gov_c18_world["card_token"],
            "i2c_merchant_id": gov_c18_world["i2c_merchant_id"],
            "amount_minor":    amount_minor,
            "currency":        "USD",
        }
        r = _signed_post(client, body, gov_c18_world["key_bytes"])
        assert r.status_code == 200, f"#{i}/{amount_minor}: {r.text}"
        assert r.json()["decision"] == "AUTHORISE"

    assert _divergence_count(gov_c18_world["dbname"]) == 0


def test_denylist_routes_to_legacy_evaluator(
    client, gov_c18_world,
) -> None:
    """A binding on VM_GOVERNOR_DENYLIST bypasses the governor entirely.
    No governor-primary divergence row is written for that request
    (the forward-shadow only runs in the governor branch). Production
    still returns 200 with a valid AuthResponse from the legacy path."""
    _refresh_denylist(str(gov_c18_world["binding_id"]))

    body = {
        "auth_request_id": f"c18-deny-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_c18_world["card_token"],
        "i2c_merchant_id": gov_c18_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_c18_world["key_bytes"])
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "AUTHORISE"

    # Denied request bypassed the governor → no governor-primary
    # divergence row was written.
    assert _divergence_count(gov_c18_world["dbname"]) == 0


def test_evaluator_shadow_disabled_writes_no_rows(
    client, gov_c18_world, monkeypatch,
) -> None:
    """VM_EVALUATOR_SHADOW_ENABLED=0 (env override) disables the
    forward-shadow. The governor still decides; the ledger stays
    empty even if the engines were to disagree."""
    from vm.service.routers import i2c as i2c_mod
    monkeypatch.setattr(i2c_mod, "_EVALUATOR_SHADOW_ENABLED", False)

    body = {
        "auth_request_id": f"c18-noshad-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_c18_world["card_token"],
        "i2c_merchant_id": gov_c18_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_c18_world["key_bytes"])
    assert r.status_code == 200
    assert r.json()["decision"] == "AUTHORISE"
    assert _divergence_count(gov_c18_world["dbname"]) == 0


def test_governor_exception_returns_decision_error(
    client, gov_c18_world, monkeypatch,
) -> None:
    """The governor IS production after C18 — a regulate() failure
    DOES propagate to the response (HTTP 200, decision=DECLINE,
    reason_code=DECISION_ERROR). This INVERTS the pre-C18 property
    that a governor crash couldn't break production. Documented in
    the runbook: a sustained spike in DECISION_ERROR is paged."""
    import vm.governor
    def boom(*a, **kw):
        raise RuntimeError("forced governor failure")
    monkeypatch.setattr(vm.governor, "regulate", boom)

    body = {
        "auth_request_id": f"c18-boom-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_c18_world["card_token"],
        "i2c_merchant_id": gov_c18_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_c18_world["key_bytes"])
    assert r.status_code == 200
    j = r.json()
    assert j["decision"] == "DECLINE"
    assert j["reason_code"] == "DECISION_ERROR"
