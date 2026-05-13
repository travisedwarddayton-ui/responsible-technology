"""Shared pytest fixtures for the decision-runtime tests.

Tests run *inside* the running `virtual-marker` container, against the
live Postgres + FalkorDB + Dragonfly the production traffic hits. This
matches the trust contract: nothing about the decision runtime is mocked
out — the test exercises the real audit chain, the real rule subgraph,
the real LangGraph.

State pollution is handled by:
  - Every fixture that inserts rows yields the row id, then deletes the
    row + any derived rows in teardown. Use `try/finally` so a mid-test
    crash still cleans up.
  - The chain-break test snapshots the row it corrupts and restores in
    teardown unconditionally.
"""

from __future__ import annotations

import os
import sys
import uuid
from typing import Any, Iterator

import pytest

# Default the normal connection to `vm_app` (NOSUPERUSER, NOBYPASSRLS) —
# matches what the production rt-service runs as, which means:
#   - The legacy RLS test suite (test_purpose_rls.py) sees the RLS bite,
#     because the connection role is correct.
#   - The decisions tests INSERT into credit.limit_event via vm_app,
#     which is what the projector does in prod — so the test path
#     exercises the real grants.
# Fixtures that need to bypass RLS (audit tamper, migrations ledger
# tamper) explicitly reach for `_su_cursor()` below.
os.environ.setdefault(
    "VM_DATABASE_URL",
    "postgresql://vm_app:vm_app@127.0.0.1:5432/vm",
)
os.environ.setdefault("VM_FALKOR_HOST", "127.0.0.1")
os.environ.setdefault("VM_FALKOR_PORT", "6379")
os.environ.setdefault("VM_FALKOR_GRAPH", "vm")
os.environ.setdefault("VM_WORKSPACE", "responsible-technology")
os.environ.setdefault("VM_DECISIONS_REPLAY_ENABLED", "1")

sys.path.insert(0, "/app/src")
sys.path.insert(0, "/app")

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from vm.db import cursor  # noqa: E402


# ── Superuser connection (for audit + ledger tampering only) ───────────


SUPERUSER_DSN = os.getenv("VM_TEST_SUPERUSER_DSN", "postgresql://vm:vm@127.0.0.1:5432/vm")


def _su_cursor():
    """Return a context-manager-cursor that connects as the `vm`
    SUPERUSER. Use sparingly — only fixtures that need to bypass RLS
    or write to audit/vm_meta tables should reach for this."""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        with psycopg.connect(SUPERUSER_DSN, row_factory=dict_row, autocommit=False) as c:
            try:
                with c.cursor() as cur:
                    yield cur
                c.commit()
            except Exception:
                c.rollback()
                raise

    return _cm()


# ── facility fixture (read-only) ────────────────────────────────────────


@pytest.fixture(scope="session")
def some_facility_id() -> str:
    """A facility_id picked from credit.facility for use in test rows."""
    with cursor() as cur:
        cur.execute("SELECT facility_id FROM credit.facility LIMIT 1")
        row = cur.fetchone()
    assert row, "bootstrap should have created at least one credit.facility"
    return str(row["facility_id"])


# ── limit_event fixtures (write + teardown) ─────────────────────────────


def _insert_limit_event(
    *,
    facility_id: str,
    change_type: str,
    rule_id: str | None,
    reason_code: str,
    contributing_rules: list[dict[str, Any]] | None = None,
    feature_snapshot: dict[str, Any] | None = None,
    reason_narrative: str = "test fixture",
) -> str:
    """Insert one row, return its event_id (str)."""
    import json as _json

    contributing = _json.dumps(contributing_rules or [])
    features = _json.dumps(feature_snapshot or {})
    with cursor() as cur:
        cur.execute(
            """
            INSERT INTO credit.limit_event
                (facility_id, previous_limit, new_limit, delta,
                 change_type, trigger_source,
                 rule_id, rule_version, reason_code, reason_narrative,
                 contributing_rules, feature_snapshot)
            VALUES (%s, 1000, 1000, 0, %s::credit.change_type_t, 'rules_engine',
                    %s, 1, %s, %s, %s::jsonb, %s::jsonb)
            RETURNING event_id
            """,
            (facility_id, change_type, rule_id, reason_code, reason_narrative,
             contributing, features),
        )
        return str(cur.fetchone()["event_id"])


def _delete_limit_event(event_id: str) -> None:
    """Best-effort teardown — also clears any divergence rows that point at it."""
    with cursor() as cur:
        cur.execute(
            "DELETE FROM audit.explain_divergence WHERE event_id = %s",
            (event_id,),
        )
        cur.execute(
            "DELETE FROM credit.limit_event WHERE event_id = %s",
            (event_id,),
        )


@pytest.fixture
def freeze_event(some_facility_id: str) -> Iterator[str]:
    """A `freeze` decision tied to R-PR-011 (a real seeded rule).

    Used by the happy-path replay test + determinism + differential tests.
    """
    event_id = _insert_limit_event(
        facility_id=some_facility_id,
        change_type="freeze",
        rule_id="R-PR-011",
        reason_code="FACILITY_SUSPEND_ACH_VELOCITY",
        contributing_rules=[{
            "rule_id": "R-PR-011",
            "tier": 1,
            "effect": "freeze",
            "priority": 1000,
        }],
        feature_snapshot={"failed_ach_24h": 5, "current_limit": 1000,
                          "jurisdiction": "US-PR"},
        reason_narrative="Suspended after 5 failed ACH deposits in 24h.",
    )
    try:
        yield event_id
    finally:
        _delete_limit_event(event_id)


@pytest.fixture
def clean_authorise_event(some_facility_id: str) -> Iterator[str]:
    """An `unfreeze` decision with NULL rule_id — the clean-authorise
    short form the renderer should produce a brief notice for."""
    # NULL rule_id + 'unfreeze' is the closest analogue in change_type_t to
    # a pass-through authorise. The renderer treats absent winning_rule
    # the same way regardless of the change_type as long as it isn't in
    # the adverse-action set.
    event_id = _insert_limit_event(
        facility_id=some_facility_id,
        change_type="unfreeze",
        rule_id=None,
        reason_code="AUTHORISE",
        contributing_rules=[],
        feature_snapshot={},
        reason_narrative="clean authorise",
    )
    try:
        yield event_id
    finally:
        _delete_limit_event(event_id)


# ── audit-chain fixtures ─────────────────────────────────────────────────


@pytest.fixture
def corrupted_audit_row() -> Iterator[dict[str, Any]]:
    """Snapshot the highest-sequence audit row, tamper its row_hash,
    yield the original values so the test can verify the break is
    reported, then restore on teardown.

    Uses the SUPERUSER cursor because `audit.event_log` is grant-locked
    against UPDATE under vm_app (immutability-by-grant). Skips cleanly
    if the audit table is empty."""
    with _su_cursor() as cur:
        cur.execute(
            "SELECT log_id, row_hash FROM audit.event_log "
            "ORDER BY sequence_no DESC LIMIT 1"
        )
        row = cur.fetchone()
    if not row:
        pytest.skip("audit.event_log is empty — no chain to corrupt")

    original_hash = row["row_hash"]
    log_id = str(row["log_id"])

    with _su_cursor() as cur:
        cur.execute(
            "UPDATE audit.event_log SET row_hash = %s WHERE log_id = %s",
            ("0" * 64, log_id),
        )
    try:
        yield {"log_id": log_id, "original_hash": original_hash}
    finally:
        # Restore unconditionally so the next test sees a clean chain.
        with _su_cursor() as cur:
            cur.execute(
                "UPDATE audit.event_log SET row_hash = %s WHERE log_id = %s",
                (original_hash, log_id),
            )
