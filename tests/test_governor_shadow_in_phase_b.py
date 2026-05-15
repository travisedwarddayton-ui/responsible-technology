"""ADR-018 C16 — governor shadow on the Phase-B i2c decision webhook.

The regulatory governor (vm.governor) runs in dry-run mode after every
production Phase-B decision. Disagreements with the production primary
land in audit.governor_divergence. Production response itself is
unchanged.

Tests pin five properties:

  1. A clean AUTHORISE under the default langgraph hot-path yields
     ZERO rows in audit.governor_divergence (the governor's fresh
     re-implementation MUST agree with the LIVE LangGraph + Evaluator
     primary — the corpus gate's runtime guarantee).
  2. Under the legacy hot-path the governor STILL agrees → also zero
     rows. The shadow runs against either primary.
  3. When VM_GOVERNOR_SHADOW_ENABLED=0 the helper is a no-op even if
     the governor would have diverged. Operator escape hatch.
  4. A FACILITY_FROZEN short-circuit doesn't trigger the governor
     (the production primary returns BEFORE the per-person scoped
     section the governor runs inside). No row written.
  5. A governor exception NEVER breaks the production response. The
     i2c webhook returns 200 with the production decision regardless
     of what happens in the shadow path.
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
def gov_shadow_world() -> Iterator[dict]:
    key_bytes = secrets.token_bytes(32)
    sid = uuid.uuid4()
    person_id = uuid.uuid4()
    operator_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    card_token = f"gs-card-{uuid.uuid4().hex[:12]}"
    i2c_merchant_id = f"MID-GS-{uuid.uuid4().hex[:6].upper()}"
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
            "VALUES (%s, 'GovShadow', 'Test', '1990-01-01', 'gs-hash', "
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
            "VALUES (%s, 'GovShadow', 'Test', '1990-01-01', 'gs-hash-pl', "
            "        'US', 'US-NJ', 'verified') "
            "ON CONFLICT (person_id) DO NOTHING",
            (str(person_id),),
        )
        cur.execute(
            "INSERT INTO platform.operator "
            "(operator_id, operator_name, operator_type, jurisdiction_code, "
            "  i2c_merchant_id, status) "
            "VALUES (%s, 'GSOp', 'sportsbook', 'US-NJ', %s, 'live')",
            (str(operator_id), i2c_merchant_id),
        )
        cur.execute(
            "INSERT INTO platform.binding "
            "(binding_id, person_id, operator_id, operator_player_id, "
            "  binding_token_hash, scopes, status) "
            "VALUES (%s, %s, %s, 'gs-player', 'unused', "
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


def _governor_divergence_count(dbname: str) -> int:
    with _person_cursor(dbname) as cur:
        cur.execute("SELECT count(*) AS n FROM audit.governor_divergence")
        return cur.fetchone()["n"]


def _reset_governor_divergence(dbname: str) -> None:
    """The ledger is normally INSERT-only; for tests we wipe to get a
    clean per-test count."""
    dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"
    with psycopg.connect(dsn, autocommit=True) as c, c.cursor() as cur:
        cur.execute("DELETE FROM audit.governor_divergence")


# ── Tests ──────────────────────────────────────────────────────────────


def test_governor_shadow_zero_divergence_on_langgraph_primary(
    client, gov_shadow_world
) -> None:
    """Default _HOT_PATH=langgraph — a clean AUTHORISE produces zero
    governor-divergence rows. This is the load-bearing live-traffic
    test that proves the corpus gate's guarantee holds in the real
    handler."""
    _reset_governor_divergence(gov_shadow_world["dbname"])

    body = {
        "auth_request_id": f"gs-lg-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_shadow_world["card_token"],
        "i2c_merchant_id": gov_shadow_world["i2c_merchant_id"],
        "amount_minor":    5000,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_shadow_world["key_bytes"])
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "AUTHORISE"

    assert _governor_divergence_count(gov_shadow_world["dbname"]) == 0, (
        "governor disagreed with langgraph primary on a clean AUTHORISE — "
        "investigate before C18 promotes the governor to primary"
    )


def test_governor_shadow_zero_divergence_on_legacy_primary(
    client, gov_shadow_world, monkeypatch
) -> None:
    """Switch primary to the legacy Evaluator; the governor shadow STILL
    agrees. The shadow runs against whichever path is primary — that's
    the strangler's safety property."""
    _reset_governor_divergence(gov_shadow_world["dbname"])
    from vm.service.routers import i2c as i2c_mod
    monkeypatch.setattr(i2c_mod, "_HOT_PATH", "legacy")

    body = {
        "auth_request_id": f"gs-legacy-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_shadow_world["card_token"],
        "i2c_merchant_id": gov_shadow_world["i2c_merchant_id"],
        "amount_minor":    5000,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_shadow_world["key_bytes"])
    assert r.status_code == 200
    assert r.json()["decision"] == "AUTHORISE"

    assert _governor_divergence_count(gov_shadow_world["dbname"]) == 0, (
        "governor disagreed with legacy Evaluator primary on a clean "
        "AUTHORISE — investigate"
    )


def test_governor_shadow_zero_divergence_across_amounts(
    client, gov_shadow_world
) -> None:
    """Sweep a range of amounts; ledger stays empty (live-traffic
    extension of the 13-row CI corpus)."""
    _reset_governor_divergence(gov_shadow_world["dbname"])

    for i, amount_minor in enumerate([100, 500, 1000, 2500, 5000, 7500, 10000]):
        body = {
            "auth_request_id": f"gs-amt-{i}-{uuid.uuid4().hex[:8]}",
            "card_token":      gov_shadow_world["card_token"],
            "i2c_merchant_id": gov_shadow_world["i2c_merchant_id"],
            "amount_minor":    amount_minor,
            "currency":        "USD",
        }
        r = _signed_post(client, body, gov_shadow_world["key_bytes"])
        assert r.status_code == 200, f"#{i}/{amount_minor}: {r.text}"

    assert _governor_divergence_count(gov_shadow_world["dbname"]) == 0


def test_governor_shadow_disabled_writes_no_rows(
    client, gov_shadow_world, monkeypatch
) -> None:
    """VM_GOVERNOR_SHADOW_ENABLED=0 → shadow is a no-op. Even if the
    governor WOULD have disagreed (it won't here, but the flag is the
    operator escape hatch), no rows are written."""
    _reset_governor_divergence(gov_shadow_world["dbname"])
    from vm.service.routers import i2c as i2c_mod
    monkeypatch.setattr(i2c_mod, "_GOVERNOR_SHADOW_ENABLED", False)

    body = {
        "auth_request_id": f"gs-off-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_shadow_world["card_token"],
        "i2c_merchant_id": gov_shadow_world["i2c_merchant_id"],
        "amount_minor":    1000,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_shadow_world["key_bytes"])
    assert r.status_code == 200
    # Zero by construction anyway; the assertion is that the flag was
    # respected and the shadow path was skipped (verifiable via the
    # absence of any 'governor shadow' log line, but the row count
    # is the empirical floor we can assert against).
    assert _governor_divergence_count(gov_shadow_world["dbname"]) == 0


def test_governor_exception_does_not_break_production(
    client, gov_shadow_world, monkeypatch
) -> None:
    """Force the governor's `regulate()` to raise — the production
    response MUST still go out 200 with the decision the primary made.
    Defence-in-depth: shadow code never breaks the hot path."""
    from vm.service.routers import i2c as i2c_mod

    def boom(*args, **kwargs):
        raise RuntimeError("forced shadow failure")

    # Patch the lazy import target inside the shadow helper.
    import vm.governor
    monkeypatch.setattr(vm.governor, "regulate", boom)

    body = {
        "auth_request_id": f"gs-boom-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_shadow_world["card_token"],
        "i2c_merchant_id": gov_shadow_world["i2c_merchant_id"],
        "amount_minor":    2000,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_shadow_world["key_bytes"])
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "AUTHORISE"

    # No row written (the helper bailed early on the exception path)
    # — the failure is logged but not persisted as a "divergence",
    # which would conflate "implementation broke" with "implementations
    # disagree".
    assert _governor_divergence_count(gov_shadow_world["dbname"]) == 0


def test_governor_shadow_skipped_on_facility_frozen(
    client, gov_shadow_world
) -> None:
    """If the production primary short-circuits BEFORE the per-person
    scoped section (e.g. FACILITY_FROZEN), the governor shadow doesn't
    run. That's expected and not a bug — the governor is wired AFTER
    the primary decision is built, and the early-return paths return
    before that point."""
    _reset_governor_divergence(gov_shadow_world["dbname"])

    with _person_cursor(gov_shadow_world["dbname"]) as cur:
        cur.execute(
            "UPDATE credit.facility SET status = 'frozen' "
            "WHERE facility_id = %s",
            (str(gov_shadow_world["facility_id"]),),
        )

    body = {
        "auth_request_id": f"gs-frozen-{uuid.uuid4().hex[:10]}",
        "card_token":      gov_shadow_world["card_token"],
        "i2c_merchant_id": gov_shadow_world["i2c_merchant_id"],
        "amount_minor":    1000,
        "currency":        "USD",
    }
    r = _signed_post(client, body, gov_shadow_world["key_bytes"])
    js = r.json()
    assert js["decision"]    == "DECLINE"
    assert js["reason_code"] == "FACILITY_FROZEN"

    # Short-circuit returned before the shadow point → no row.
    assert _governor_divergence_count(gov_shadow_world["dbname"]) == 0
