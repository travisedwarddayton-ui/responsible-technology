"""Spec §6.1 — lawful-basis catalog tests."""
from __future__ import annotations

import os
import pathlib

import pytest
import yaml

from vm.compliance import (
    BasisLookupError,
    ProcessingBasis,
    VALID_BASES,
    get_basis,
    list_bases,
    load_catalog_from_yaml,
)
from vm.compliance.basis import VALID_BASES as _VALID  # also exported via __init__? we import direct

INTEGRATION = os.getenv("VM_INTEGRATION_TESTS", "1") == "1"
CATALOG = pathlib.Path(__file__).parent.parent / "ontology" / "compliance" / "processing_basis.yaml"


# ── Pure / static checks ──────────────────────────────────────────────────

def test_yaml_catalog_well_formed():
    """Every YAML entry has the required fields and a valid basis."""
    doc = yaml.safe_load(CATALOG.read_text())
    entries = doc["processing_bases"]
    assert len(entries) >= 8, f"expected ≥8 catalog entries, got {len(entries)}"
    seen = set()
    for e in entries:
        for k in ("table", "purpose", "lawful_basis", "retention_days"):
            assert k in e, f"entry missing {k!r}: {e}"
        assert e["lawful_basis"] in _VALID, (
            f"bad lawful_basis {e['lawful_basis']!r} in {e['table']}/{e['purpose']}"
        )
        assert e["retention_days"] > 0
        key = (e["table"], e["purpose"])
        assert key not in seen, f"duplicate (table, purpose): {key}"
        seen.add(key)


def test_processing_basis_dataclass_validates_basis():
    with pytest.raises(ValueError, match="unknown lawful_basis"):
        ProcessingBasis(
            table_name="x", purpose="y",
            lawful_basis="not_a_basis",
            retention_days=30, dpia_required=False,
            citation=None, notes=None,
        )


# ── Integration ───────────────────────────────────────────────────────────

@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_get_basis_kyc_returns_legal_obligation():
    b = get_basis("identity.person", "kyc_verification")
    assert b.lawful_basis == "legal_obligation"
    assert b.retention_days >= 2555  # 7y AML floor
    assert b.dpia_required is False


@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_get_basis_fraud_prevention_requires_dpia():
    b = get_basis("identity.person", "fraud_prevention")
    assert b.lawful_basis == "legitimate_interests"
    assert b.dpia_required is True


@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_get_basis_unknown_pair_fails_closed():
    with pytest.raises(BasisLookupError, match="no lawful basis"):
        get_basis("identity.person", "marketing_email")


@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_list_bases_for_table_returns_all_purposes():
    rows = list_bases(table="identity.person")
    purposes = {r.purpose for r in rows}
    # All 4 identity.person purposes from the catalog must be present
    assert {"kyc_verification", "fraud_prevention",
            "regulatory_reporting", "model_training"}.issubset(purposes)


@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_load_catalog_is_idempotent():
    """Running the loader twice in a row produces the same row count."""
    n1 = load_catalog_from_yaml(CATALOG)
    n2 = load_catalog_from_yaml(CATALOG)
    assert n1 == n2
    assert n1 >= 8
