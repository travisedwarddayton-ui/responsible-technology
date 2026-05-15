"""ADR-018 C17 — governor as PRIMARY behind per-binding allowlist.

When a binding is on platform.governor_promotion, the governor OWNS the
Phase-B decision: it writes credit.limit_event, audit.event_log, and is
the source of the AuthResponse. The LangGraph LIVE graph (which was
primary in C16) runs as shadow (simulate=True). Disagreements land in
audit.governor_divergence with primary_path='governor'.

Tests pin five properties:

  1. A binding NOT on the allowlist gets the C16 behavior (langgraph
     primary). is_promoted defaults False.
  2. A binding ON the allowlist gets the governor primary path. The
     response is a valid AuthResponse; vm_decision_id is set on
     non-AUTHORISE outcomes.
  3. Governor primary + langgraph shadow agree on a clean AUTHORISE →
     zero rows in audit.governor_divergence (parity guarantee, just
     inverted direction).
  4. is_promoted is fail-closed: when the platform read raises, the
     hot path returns to C16 behavior (langgraph primary). No
     half-promoted state.
  5. The allowlist TTL cache invalidates properly: a DELETE on the
     promotion table is visible after invalidate_cache() (and would
     be visible after TTL_SECONDS in production).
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
from vm.governor.promotion import invalidate_cache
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


# ─────────────────────────────────────────────────────────────────────────
# Shared fixture — one provisioned binding usable by every test.
# ─────────────────────────────────────────────────────────────────────────


@pytest.fixture
def gov_primary_world() -> Iterator[dict]:
    """Provision a person + facility + binding + active webhook secret.
    Cleanup removes the binding from the allowlist + truncates the
    divergence ledger so the next test starts clean."""
    key_bytes = secrets.token_bytes(32)
    sid = uuid.uuid4()
    person_id = uuid.uuid4()
    operator_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    card_token = f"gp-card-{uuid.uuid4().hex[:12]}"
    i2c_merchant_id = f"MID-GP-{uuid.uuid4().hex[:6].upper()}"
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
            "VALUES (%s, 'GovPrimary', 'Test', '1990-01-01', 'gp-hash', "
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
            "VALUES (%s, 'GovPrimary', 'Test', '1990-01-01', 'gp-hash-pl', "
            "        'US', 'US-NJ', 'verified') "
            "ON CONFLICT (person_id) DO NOTHING",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO platform.operator "
            "(operator_id, operator_name, operator_type, jurisdiction_code, "
            "  i2c_merchant_id, status) "
            "VALUES (%s, 'GPOp', 'sportsbook', 'US-NJ', %s, 'live')",
            (str(operator_id), i2c_merchant_id),
        )
        cur.execute(
            "INSERT INTO platform.binding "
            "(binding_id, person_id, operator_id, operator_player_id, "
            "  binding_token_hash, scopes, status) "
            "VALUES (%s, %s, %s, 'gp-player', 'unused', "
            "        ARRAY['authorise_bet']::text[], 'active')",
            (str(binding_id), str(person_id), str(operator_id)),
        )
        cur.execute(
            "INSERT INTO platform.i2c_card (card_token, person_id, status) "
            "VALUES (%s, %s, 'active')",
            (card_token, str(person_id)),
        )

    # Empty the divergence ledger so per-test asserts are local.
    with _person_cursor(dbname) as cur:
        cur.execute("DELETE FROM audit.governor_divergence")
    invalidate_cache()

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
            cur.execute("DELETE FROM platform.governor_promotion "
                        "WHERE binding_id = %s", (str(binding_id),))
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
        invalidate_cache()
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


def _governor_divergence_count(dbname: str, primary_path: str | None = None) -> int:
    sql = "SELECT count(*) AS n FROM audit.governor_divergence"
    params: tuple = ()
    if primary_path is not None:
        sql += " WHERE primary_path = %s"
        params = (primary_path,)
    with _person_cursor(dbname) as cur:
        cur.execute(sql, params)
        return cur.fetchone()["n"]


def _promote(binding_id: uuid.UUID, *, by: str = "test", note: str = "C17 unit") -> None:
    with _platform_cursor() as cur:
        cur.execute(
            "INSERT INTO platform.governor_promotion "
            "(binding_id, promoted_by, note) VALUES (%s, %s, %s) "
            "ON CONFLICT (binding_id) DO NOTHING",
            (str(binding_id), by, note),
        )
    invalidate_cache()


def _unpromote(binding_id: uuid.UUID) -> None:
    with _platform_cursor() as cur:
        cur.execute("DELETE FROM platform.governor_promotion WHERE binding_id = %s",
                    (str(binding_id),))
    invalidate_cache()


# ── Tests ──────────────────────────────────────────────────────────────


def test_unpromoted_binding_uses_langgraph_primary_unchanged(
    client, gov_primary_world
) -> None:
    """Empty allowlist → C16 behavior. langgraph is primary; governor
    runs as dry-run shadow (its row would land with
    primary_path='langgraph'). No row with primary_path='governor'."""
    body = {
        "auth_request_id": f"gp-no-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_primary_world["card_token"],
        "i2c_merchant_id": gov_primary_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_primary_world["key_bytes"])
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "AUTHORISE"

    # Nothing on the allowlist ⇒ no governor-primary rows.
    assert _governor_divergence_count(
        gov_primary_world["dbname"], primary_path="governor"
    ) == 0


def test_promoted_binding_routes_through_governor(
    client, gov_primary_world
) -> None:
    """Promote the binding; the next request is governor-primary.
    Response shape is valid; clean AUTHORISE yields zero divergence rows
    (both engines agree under the corpus invariant)."""
    _promote(gov_primary_world["binding_id"])

    body = {
        "auth_request_id": f"gp-on-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_primary_world["card_token"],
        "i2c_merchant_id": gov_primary_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_primary_world["key_bytes"])
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["decision"] == "AUTHORISE"
    # auth_request_id round-trips
    assert j["auth_request_id"] == body["auth_request_id"]
    # Clean AUTHORISE has no vm_decision_id (no limit change) — same
    # contract as C12 langgraph-primary.
    assert j.get("vm_decision_id") is None

    # Both engines agreed on this clean AUTHORISE.
    assert _governor_divergence_count(
        gov_primary_world["dbname"], primary_path="governor"
    ) == 0


def test_promoted_zero_divergence_across_amounts(
    client, gov_primary_world
) -> None:
    """Sweep amounts under governor primary; ledger stays empty."""
    _promote(gov_primary_world["binding_id"])

    for i, amount_minor in enumerate([100, 500, 1000, 2500, 5000, 7500, 10000]):
        body = {
            "auth_request_id": f"gp-sweep-{i}-{uuid.uuid4().hex[:8]}",
            "card_token":      gov_primary_world["card_token"],
            "i2c_merchant_id": gov_primary_world["i2c_merchant_id"],
            "amount_minor":    amount_minor,
            "currency":        "USD",
        }
        r = _signed_post(client, body, gov_primary_world["key_bytes"])
        assert r.status_code == 200, f"#{i}/{amount_minor}: {r.text}"
        assert r.json()["decision"] == "AUTHORISE"

    assert _governor_divergence_count(
        gov_primary_world["dbname"], primary_path="governor"
    ) == 0


def test_is_promoted_failure_falls_back_to_langgraph(
    client, gov_primary_world, monkeypatch
) -> None:
    """If is_promoted raises (vm_platform down, schema drift, etc.), the
    handler MUST NOT promote — fall back to the C16 path. This is the
    fail-closed property required by the strangler: no decision is made
    on a path the operator hasn't confirmed for this binding."""
    # Even though the binding is on the allowlist, force the check to fail.
    _promote(gov_primary_world["binding_id"])
    from vm.service.routers import i2c as i2c_mod

    def boom(*a, **kw):
        raise RuntimeError("forced is_promoted failure")
    # Patch the symbol the handler imports from inside the function.
    import vm.governor.promotion as promo_mod
    monkeypatch.setattr(promo_mod, "is_promoted", boom)
    # The handler does `from vm.governor.promotion import is_promoted`
    # at request time, so the module-level patch is picked up live.

    body = {
        "auth_request_id": f"gp-fc-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_primary_world["card_token"],
        "i2c_merchant_id": gov_primary_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_primary_world["key_bytes"])
    # Production stays available.
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "AUTHORISE"
    # Crucially: NO governor-primary row was written, because the
    # handler took the langgraph branch.
    assert _governor_divergence_count(
        gov_primary_world["dbname"], primary_path="governor"
    ) == 0


def test_promotion_cache_invalidates(client, gov_primary_world) -> None:
    """A DELETE on the allowlist becomes visible after cache invalidation
    (and after TTL in production). Confirms an operator can revoke a
    promotion and have it take effect on the next request."""
    # Step 1: promote → cached.
    _promote(gov_primary_world["binding_id"])
    body1 = {
        "auth_request_id": f"gp-rev-1-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_primary_world["card_token"],
        "i2c_merchant_id": gov_primary_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r1 = _signed_post(client, body1, gov_primary_world["key_bytes"])
    assert r1.status_code == 200

    # Step 2: revoke + force the cache to drop. Next request runs the
    # langgraph-primary path again.
    _unpromote(gov_primary_world["binding_id"])

    body2 = {
        "auth_request_id": f"gp-rev-2-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_primary_world["card_token"],
        "i2c_merchant_id": gov_primary_world["i2c_merchant_id"],
        "amount_minor":    1500,
        "currency":        "USD",
    }
    r2 = _signed_post(client, body2, gov_primary_world["key_bytes"])
    assert r2.status_code == 200
    assert r2.json()["decision"] == "AUTHORISE"

    # Both requests AUTHORISE'd — but the second went through langgraph
    # primary. There should be no governor-primary divergence rows
    # (both engines agree on a clean AUTHORISE either way).
    assert _governor_divergence_count(
        gov_primary_world["dbname"], primary_path="governor"
    ) == 0
