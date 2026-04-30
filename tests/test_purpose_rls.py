"""Spec §6.2 — purpose-binding RLS.

Three properties:
  1. SELECT without vm.purpose set → 0 rows (deny by default).
  2. SELECT with an unregistered purpose → 0 rows (catalog is the
     authority; arbitrary strings don't unlock the table).
  3. SELECT with a registered purpose → real rows.

Plus: with_purpose() validates the purpose against
compliance.processing_basis on entry and refuses unregistered strings
*before* hitting RLS — defence in depth.
"""
from __future__ import annotations

import os
import uuid

import pytest

from vm.compliance import UnknownPurposeError, with_purpose, current_purpose
from vm.db import cursor

INTEGRATION = os.getenv("VM_INTEGRATION_TESTS", "1") == "1"
pytestmark = pytest.mark.skipif(not INTEGRATION, reason="needs live postgres + RLS")


def _alice_id() -> str:
    return "00000000-0000-0000-0000-0000000000a1"


def test_select_without_purpose_returns_zero_rows():
    """RLS denies the read when vm.purpose is not set on the txn."""
    with cursor() as cur:
        # Be explicit: clear any leaked GUC
        cur.execute("SELECT set_config('vm.purpose', '', true)")
        cur.execute(
            "SELECT person_id FROM identity.person WHERE person_id = %s",
            (_alice_id(),),
        )
        rows = cur.fetchall()
    assert rows == [], f"expected RLS deny, got {len(rows)} rows"


def test_select_with_unregistered_purpose_via_raw_set_returns_zero_rows():
    """Even if a developer bypasses with_purpose() and sets the GUC by hand
    to a string we never registered, RLS still denies. Fail-closed."""
    with cursor() as cur:
        cur.execute("SELECT set_config('vm.purpose', %s, true)",
                    ("definitely-not-a-real-purpose",))
        cur.execute(
            "SELECT person_id FROM identity.person WHERE person_id = %s",
            (_alice_id(),),
        )
        rows = cur.fetchall()
    assert rows == [], "RLS must deny unregistered purposes even when the GUC is forced"


def test_select_with_registered_purpose_returns_real_rows():
    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        cur.execute(
            "SELECT person_id, jurisdiction_code, kyc_status "
            "FROM identity.person WHERE person_id = %s",
            (_alice_id(),),
        )
        row = cur.fetchone()
    assert row is not None
    assert str(row["person_id"]) == _alice_id()
    assert row["kyc_status"] in ("verified", "pending", "rejected", "expired")


def test_with_purpose_rejects_unknown_purpose_before_query():
    """Defence in depth: catalog lookup fails before we even reach RLS."""
    with cursor() as cur:
        with pytest.raises(UnknownPurposeError, match="not registered"):
            with with_purpose(cur, "social_engineering_research"):
                pass


def test_with_purpose_rejects_empty_string():
    with cursor() as cur:
        with pytest.raises(ValueError, match="non-empty"):
            with with_purpose(cur, ""):
                pass


def test_purpose_does_not_leak_across_transactions():
    """SET LOCAL is txn-scoped — next txn must start with no purpose."""
    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        assert current_purpose(cur) == "consumer_credit_decision"
    with cursor() as cur:
        # Fresh txn — should have no purpose, hence no rows
        assert (current_purpose(cur) or "") == ""
        cur.execute(
            "SELECT person_id FROM identity.person WHERE person_id = %s",
            (_alice_id(),),
        )
        assert cur.fetchall() == []


def test_authorise_hot_path_still_works():
    """End-to-end: the evaluator's _load_person sets the purpose.
    If RLS were misconfigured for the hot path, /authorise would fail
    silently (zero person rows → empty ctx → wrong rules fire).

    We assert by directly invoking _load_person with the right purpose.
    """
    from vm.evaluator.engine import Evaluator
    e = Evaluator(rules=[])
    person = e._load_person(_alice_id())
    assert person, "evaluator must be able to load identity.person rows"
    assert "kyc_status" in person
