"""Test the remediation parser produces consistent WorkItems from disk.

Host-side fast test — no DB. Validates the contract between
docs/gap-analysis.md + docs/remediation/specs/ and the WorkItem queue
the rest of the graph runs over.
"""
from __future__ import annotations

import pathlib

import pytest

from vm.workflows.remediation.parser import (
    extract_work_items,
    gap_analysis_sha,
    load_engineering_spec,
    load_gap_analysis_index,
)

REPO = pathlib.Path(__file__).resolve().parent.parent
GAP_PATH = REPO / "docs" / "gap-analysis.md"
SPECS_DIR = REPO / "docs" / "remediation" / "specs"


def test_gap_analysis_file_exists():
    assert GAP_PATH.is_file(), f"missing {GAP_PATH}"


def test_gap_analysis_sha_is_stable():
    a = gap_analysis_sha(str(GAP_PATH))
    b = gap_analysis_sha(str(GAP_PATH))
    assert a == b
    assert len(a) == 64  # sha256 hex


def test_gap_analysis_roadmap_has_p0_through_p2():
    rows = load_gap_analysis_index(str(GAP_PATH))
    by_tier = {"P0": 0, "P1": 0, "P2": 0}
    for r in rows:
        by_tier[r["priority"]] = by_tier.get(r["priority"], 0) + 1
    assert by_tier["P0"] == 6, f"expected 6 P0 rows, got {by_tier['P0']}"
    assert by_tier["P1"] == 6, f"expected 6 P1 rows, got {by_tier['P1']}"
    assert by_tier["P2"] == 5, f"expected 5 P2 rows, got {by_tier['P2']}"


def test_specs_dir_has_six_p0_files():
    files = sorted(SPECS_DIR.glob("P0-*.md"))
    assert len(files) == 6, f"expected 6 P0 spec files, got {len(files)}"


def test_each_p0_spec_loads_with_required_fields():
    for f in sorted(SPECS_DIR.glob("P0-*.md")):
        spec = load_engineering_spec(str(f))
        assert spec["spec_id"], f"{f.name}: missing spec_id"
        assert spec["priority"] == "P0", f"{f.name}: priority != P0"
        assert spec["item_type"] in {
            "mechanical_edit", "code_proposal", "doc_edit",
            "schema_migration", "infra_change", "human_review",
        }, f"{f.name}: bad item_type {spec['item_type']!r}"
        # Acceptance criteria + invariants are not strictly required by
        # parser but every shipping P0 must have at least one of each.
        assert spec["acceptance_criteria"], f"{f.name}: no acceptance criteria"


def test_extract_work_items_produces_one_per_spec():
    items = extract_work_items(str(SPECS_DIR))
    spec_ids = {i["spec_id"] for i in items}
    # P0 set must be fully present; P1/P2 grow as specs are drafted.
    assert {"P0-1", "P0-2", "P0-3", "P0-4", "P0-5", "P0-6"}.issubset(spec_ids)
    assert len(items) == len(sorted(SPECS_DIR.glob("*.md")))
    for wi in items:
        assert wi["status"] == "pending"
        assert wi["attempts"] == 0
        assert wi["id"] and len(wi["id"]) == 16
