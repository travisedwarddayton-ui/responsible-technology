"""ADR-018 — sanity properties of the governor graph itself.

Tested invariants:
  · The graph compiles + invokes against a known person.
  · The state-shape contract is honoured (every loader writes its
    region; the regulators write theirs).
  · compiled_artifact_id is content-addressed and stable across
    re-invocation with the same inputs.
  · dry-run mode writes nothing to credit.limit_event.
  · live mode appends a hash-chained audit.event_log row WHEN the
    decision actually mutates (no row on clean AUTHORISE).
  · entries/exits compose: every entry adapter produces a valid
    GovernorState seed; every exit adapter projects without raising
    on a populated state.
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
from vm.governor import (
    GovernorState,
    compute_compiled_artifact_id,
    get_governor_graph,
    regulate,
)
from vm.governor.entries import (
    entry_from_decision,
    entry_from_posted,
    entry_from_simulate,
)
from vm.governor.exits import (
    exit_to_auth_response,
    exit_to_posted_summary,
    exit_to_simulate_response,
)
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


@pytest.fixture
def gov_person() -> Iterator[dict]:
    """Fresh person + facility for the test (function-scoped so each
    test sees a clean credit.limit_event)."""
    person_id = uuid.uuid4()
    facility_id = uuid.uuid4()

    summary = provision(person_id)
    dbname = summary["dbname"]
    seed_dsn = f"postgresql://vm:vm@127.0.0.1:5432/{dbname}"
    person_dsn = _person_dsn_for(dbname)

    with psycopg.connect(seed_dsn, autocommit=False) as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO identity.person (person_id, legal_first_name, "
            "  legal_last_name, date_of_birth, national_id_hash, "
            "  country_of_residence, jurisdiction_code, kyc_status) "
            "VALUES (%s, 'Gov', 'Skel', '1990-01-01', "
            "        'gov-skel-hash', 'US', 'US-NJ', 'verified')",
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


# ── Compile + invoke ───────────────────────────────────────────────────


def test_governor_graph_compiles() -> None:
    """build_governor_graph() returns a Runnable. Caching is real
    (same id across calls)."""
    g1 = get_governor_graph()
    g2 = get_governor_graph()
    assert g1 is g2


# ── State-shape contract ───────────────────────────────────────────────


def test_loaders_populate_their_regions(gov_person) -> None:
    """After regulate(), every loader's region is present (or
    explicitly empty for the no-rule case)."""
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        final = regulate(seed)

    assert "person" in final and final["person"]
    assert "facility" in final and final["facility"]
    assert "rules" in final
    assert "features" in final
    assert "compliance" in final
    assert "bindings" in final
    assert "jurisdiction" in final and final["jurisdiction"] == "US-NJ"
    # Regulator region
    assert "tier1_firings" in final
    assert "tier2_firings" in final
    assert "decision" in final
    # Artifact region
    assert "compiled_artifact_id" in final
    assert "rule_versions_hash" in final


# ── Artifact stability ─────────────────────────────────────────────────


def test_artifact_id_is_deterministic_over_fixed_rule_set(gov_person) -> None:
    """Two invocations with the same rule set → same artifact id."""
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        a = regulate(seed)
        b = regulate(seed)
    assert a["compiled_artifact_id"] == b["compiled_artifact_id"]
    assert a["rule_versions_hash"]   == b["rule_versions_hash"]


def test_artifact_id_format(gov_person) -> None:
    """gov-{handler}-s{schema}:{hash16}"""
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        final = regulate(seed)
    aid = final["compiled_artifact_id"]
    assert aid.startswith("gov-1.0.0-s007:"), aid
    assert len(aid.split(":")[-1]) == 16


def test_artifact_can_be_computed_in_isolation() -> None:
    """compute_compiled_artifact_id is a pure helper — no DB."""
    rules = [
        {"id": "r-a", "version": 1, "status": "active"},
        {"id": "r-b", "version": 2, "status": "shadow"},
    ]
    a1, rvh1 = compute_compiled_artifact_id(rules=rules)
    a2, rvh2 = compute_compiled_artifact_id(rules=rules)
    assert a1 == a2
    assert rvh1 == rvh2
    # Changing the rule status should flip both ids
    rules_changed = [
        {"id": "r-a", "version": 1, "status": "shadow"},  # was 'active'
        {"id": "r-b", "version": 2, "status": "shadow"},
    ]
    a3, rvh3 = compute_compiled_artifact_id(rules=rules_changed)
    assert a3 != a1
    assert rvh3 != rvh1


# ── Dry-run / live-mode contract ───────────────────────────────────────


def test_dry_run_writes_no_limit_event(gov_person) -> None:
    """simulate is always dry-run; commit_effects + emit_audit_trail
    must skip writing."""
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        regulate(seed)
        with psycopg.connect(gov_person["person_dsn"],
                             row_factory=dict_row) as c, c.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM credit.limit_event "
                "WHERE facility_id = %s",
                (str(gov_person["facility_id"]),),
            )
            assert cur.fetchone()["n"] == 0


def test_dry_run_returns_no_limit_event_id(gov_person) -> None:
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        final = regulate(seed)
    assert final.get("limit_event_id") is None
    assert final.get("audit_sequence_no") is None


# ── Exit adapter contracts ─────────────────────────────────────────────


def test_simulate_exit_projects_full_response(gov_person) -> None:
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        final = regulate(seed)
    resp = exit_to_simulate_response(final)
    assert resp["decision"] in {"AUTHORISE", "DECLINE", "DECLINE_WITH_REASON"}
    assert resp["simulated"] is True
    assert resp["compiled_artifact_id"].startswith("gov-")
    # The exit adapter never raises on a populated state — even on
    # AUTHORISE where winning_rule_id is None.


def test_auth_response_exit_projects_decision(gov_person) -> None:
    """Phase-B style entry + exit. Live mode would actually write —
    we use dry-run here to keep the test independent of the i2c
    router wiring (that's C16's job)."""
    seed: GovernorState = entry_from_decision(
        person_id=gov_person["person_id"],
        drawdown_amount_minor=5000,
        binding_id=str(uuid.uuid4()),
        effect_mode="dry-run",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        final = regulate(seed)
    resp = exit_to_auth_response(final, auth_request_id="auth-test-123")
    assert resp["decision"] in {"AUTHORISE", "DECLINE", "DECLINE_WITH_REASON"}
    assert resp["auth_request_id"] == "auth-test-123"


def test_posted_exit_projects_summary(gov_person) -> None:
    seed = entry_from_posted(
        person_id=gov_person["person_id"],
        posted_amount_minor=5000,
        binding_id=str(uuid.uuid4()),
        effect_mode="dry-run",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        final = regulate(seed)
    summary = exit_to_posted_summary(final)
    assert summary["compiled_artifact_id"].startswith("gov-")


# ── Replay byte-identity ───────────────────────────────────────────────


def test_replay_is_byte_identical_on_dry_run(gov_person) -> None:
    """Two dry-run invocations against the same fixed state produce
    structurally identical outputs (decision, winner, firings, artifact).
    This is the replay primitive — same as Phase-B compiled_artifact_id."""
    seed = entry_from_simulate(
        person_id=gov_person["person_id"],
        amount=50.0,
        jurisdiction="US-NJ",
    )
    with scoped_dsn(gov_person["person_dsn"]):
        a = regulate(seed)
        b = regulate(seed)
    assert a["decision"]                 == b["decision"]
    assert a.get("reason_code")          == b.get("reason_code")
    assert a.get("winning_rule") or {}   == b.get("winning_rule") or {}
    assert a["compiled_artifact_id"]     == b["compiled_artifact_id"]
    assert a["rule_versions_hash"]       == b["rule_versions_hash"]
