"""Spec §6.4 — decision replay smoke test.

Insert a synthetic credit.limit_event, replay it, and verify the tool
returns a usable ReplayResult. We can't assert winner_match=True here
because the synthetic snapshot is contrived (no real rule fires against
it deliberately), but we *can* assert:

  * the tool reads the event back without error
  * the data-shape contract is intact (ids, drift sets, isoformat dates)
  * an empty feature_snapshot triggers the documented note
  * contributor_match is honestly reported

Run: pytest tests/test_replay.py — requires postgres + falkordb up.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone

import pytest

from vm.db import cursor

# These tests need a live stack. Skip otherwise.
INTEGRATION = os.getenv("VM_INTEGRATION_TESTS", "1") == "1"
pytestmark = pytest.mark.skipif(
    not INTEGRATION, reason="set VM_INTEGRATION_TESTS=1 with stack running"
)


def _seed_synthetic_event() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Insert a person + facility + limit_event row. Returns (event_id, facility_id, person_id)."""
    from vm.compliance import with_purpose
    person_id = uuid.uuid4()
    facility_id = uuid.uuid4()
    event_id = uuid.uuid4()
    with cursor() as cur, with_purpose(cur, "kyc_verification"):
        cur.execute(
            """
            INSERT INTO identity.person
              (person_id, legal_first_name, legal_last_name, date_of_birth,
               national_id_hash, country_of_residence, jurisdiction_code,
               kyc_tier, kyc_status)
            VALUES (%s, 'Replay', 'Test', '1990-01-01',
                    %s, 'US', 'US-NJ', 'tier_2', 'verified')
            """,
            (str(person_id), f"hash-{person_id.hex[:12]}"),
        )
        cur.execute(
            """
            INSERT INTO credit.facility
              (facility_id, person_id, status, currency,
               origination_limit, current_limit, available_credit,
               outstanding_balance, utilisation_pct, apr,
               affordability_score)
            VALUES (%s, %s, 'active', 'USD', 1000, 1000, 1000, 0, 0, 0, 50)
            """,
            (str(facility_id), str(person_id)),
        )
        cur.execute(
            """
            INSERT INTO credit.limit_event
              (event_id, facility_id, previous_limit, new_limit, delta,
               change_type, trigger_source, rule_id, rule_version, actor_id,
               reason_code, contributing_rules, feature_snapshot, effective_at)
            VALUES (%s, %s, 1000, 700, -300,
                    'decrease', 'rules_engine', 'R-DEMO-001', 1, 'replay-test',
                    'BEHAVIOURAL_DECREASE',
                    %s::jsonb, %s::jsonb, now())
            """,
            (
                str(event_id), str(facility_id),
                json.dumps([{"id": "R-DEMO-001", "effect": "decrease"}]),
                json.dumps({}),  # empty feature_snapshot — exercises the documented note
            ),
        )
    return event_id, facility_id, person_id


def _cleanup(event_id: uuid.UUID, facility_id: uuid.UUID, person_id: uuid.UUID) -> None:
    from vm.compliance import with_purpose
    with cursor() as cur, with_purpose(cur, "kyc_verification"):
        cur.execute("DELETE FROM credit.limit_event WHERE event_id = %s", (str(event_id),))
        cur.execute("DELETE FROM credit.facility WHERE facility_id = %s", (str(facility_id),))
        cur.execute("DELETE FROM identity.person WHERE person_id = %s", (str(person_id),))


def test_replay_event_returns_well_formed_result():
    from vm.tools.replay import replay_event

    event_id, facility_id, person_id = _seed_synthetic_event()
    try:
        result = replay_event(event_id)
    finally:
        _cleanup(event_id, facility_id, person_id)

    assert result.limit_event_id == str(event_id)
    assert result.facility_id == str(facility_id)
    assert result.original_winner == "R-DEMO-001"
    assert result.original_contributors == ["R-DEMO-001"]
    # Synthetic feature_snapshot is empty so replay shouldn't pick R-DEMO-001
    # (it's not even in the live rule set). Drift-out should reflect that.
    assert "R-DEMO-001" in result.drift_out
    assert result.winner_match is False
    assert result.contributor_match is False
    # The empty-snapshot note must be present
    assert any("feature_snapshot was empty" in n for n in result.notes)
    # iso datetime
    datetime.fromisoformat(result.effective_at)


def test_replay_latest_returns_list():
    from vm.tools.replay import replay_latest

    event_id, facility_id, person_id = _seed_synthetic_event()
    try:
        results = replay_latest(facility_id=str(facility_id), limit=5)
    finally:
        _cleanup(event_id, facility_id, person_id)

    assert len(results) == 1
    assert results[0].limit_event_id == str(event_id)


def test_replay_event_missing_raises():
    from vm.tools.replay import replay_event

    with pytest.raises(ValueError, match="not found"):
        replay_event(uuid.uuid4())
