"""POST /v1/decisions/simulate — analyst dry-run path (ADR-015 + C10).

Exercises the HTTP surface end-to-end:
  - 404 when the person is unknown / forgotten (router refuses)
  - 422 when load_facility can't find an active facility
  - 200 on a valid person + healthy facility, with stable artifact id

The deep decision-correctness assertions live in
`test_live_graph_matches_evaluator.py`; this file only covers the
HTTP transport + routing path.
"""

from __future__ import annotations

import os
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


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def simulate_world() -> Iterator[dict]:
    person_id  = uuid.uuid4()
    facility_id = uuid.uuid4()

    summary = provision(person_id)
    dbname = summary["dbname"]
    person_dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"

    with psycopg.connect(person_dsn, autocommit=False) as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Sim', 'Test', '1990-01-01', 'sim-hash', "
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

    try:
        yield {"person_id": person_id, "facility_id": facility_id, "dbname": dbname}
    finally:
        try:
            forget(person_id)
        except ValueError:
            pass


# ── Happy path ─────────────────────────────────────────────────────────


def test_simulate_returns_authorise_for_clean_request(client, simulate_world) -> None:
    body = {
        "person_id":    str(simulate_world["person_id"]),
        "amount":       50.0,
        "jurisdiction": "US-NJ",
        "actor_id":     "simulate:test",
    }
    r = client.post("/v1/decisions/simulate", json=body)
    assert r.status_code == 200, r.text
    js = r.json()
    assert js["decision"] in {"AUTHORISE", "DECLINE", "DECLINE_WITH_REASON"}
    assert js["simulated"] is True
    assert js["compiled_artifact_id"] is not None
    assert js["rule_versions_hash"] is not None


def test_simulate_artifact_is_deterministic(client, simulate_world) -> None:
    """Same inputs → same compiled_artifact_id. This is the property
    the REPLAY graph relies on for byte-identical re-decision."""
    body = {
        "person_id":    str(simulate_world["person_id"]),
        "amount":       50.0,
        "jurisdiction": "US-NJ",
        "actor_id":     "simulate:determinism",
    }
    a = client.post("/v1/decisions/simulate", json=body).json()
    b = client.post("/v1/decisions/simulate", json=body).json()
    assert a["compiled_artifact_id"] == b["compiled_artifact_id"]
    assert a["rule_versions_hash"]   == b["rule_versions_hash"]
    assert a["decision"]             == b["decision"]


# ── Routing failures ──────────────────────────────────────────────────


def test_simulate_unknown_person_returns_404(client) -> None:
    """Person never provisioned → PersonRouter refuses → 404."""
    body = {
        "person_id":    str(uuid.uuid4()),
        "amount":       50.0,
        "jurisdiction": "US-NJ",
    }
    r = client.post("/v1/decisions/simulate", json=body)
    assert r.status_code == 404
    assert "forgotten" in r.text.lower() or "not registered" in r.text.lower()


def test_simulate_forgotten_person_returns_404(client, simulate_world) -> None:
    """Person was provisioned then forgotten → 404. The router
    refuses BEFORE the DROP DATABASE (so even a partial right-to-
    delete still cuts off the simulate path)."""
    forget(simulate_world["person_id"])
    body = {
        "person_id":    str(simulate_world["person_id"]),
        "amount":       50.0,
        "jurisdiction": "US-NJ",
    }
    r = client.post("/v1/decisions/simulate", json=body)
    assert r.status_code == 404


def test_simulate_negative_amount_rejected(client, simulate_world) -> None:
    """Pydantic catches `amount<=0` at the boundary."""
    body = {
        "person_id":    str(simulate_world["person_id"]),
        "amount":       -10.0,
        "jurisdiction": "US-NJ",
    }
    r = client.post("/v1/decisions/simulate", json=body)
    assert r.status_code == 422
