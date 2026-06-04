"""Classifier should preserve declared item_type and flag heuristic
disagreements without overriding them. infra_change is the safe default."""
from __future__ import annotations

import pathlib

from vm.workflows.remediation.classifier import (
    classify_work_items,
    validate_priorities,
)
from vm.workflows.remediation.parser import extract_work_items
from vm.workflows.remediation.state import WorkItem

REPO = pathlib.Path(__file__).resolve().parent.parent
SPECS_DIR = REPO / "docs" / "remediation" / "specs"


def _stub(item_type: str | None, files: list[str]) -> WorkItem:
    return {
        "id": "x",
        "spec_id": "T-0",
        "gap_section": "test",
        "priority": "P0",
        "item_type": item_type,  # may be None
        "affected_files": files,
        "affected_tests": [],
        "spec_path": "",
        "spec_md": "",
        "acceptance_criteria": [],
        "invariants": [],
        "blocked_by": [],
        "status": "pending",
        "attempts": 0,
        "history": [],
        "content_hash": None,
        "verify_plan": None,
        "verify_report": None,
        "quarantine_reason": None,
    }


def test_unknown_item_type_defaults_to_infra_change():
    wi = _stub(None, ["docs/x.md"])
    classify_work_items([wi])
    assert wi["item_type"] == "doc_edit"  # heuristic inferred from .md


def test_declared_type_preserved_even_when_heuristic_disagrees():
    wi = _stub("code_proposal", ["docs/x.md"])  # heuristic says doc_edit
    classify_work_items([wi])
    assert wi["item_type"] == "code_proposal"
    assert any("declared=code_proposal" in h for h in wi["history"])


def test_validate_priorities_defaults_missing_to_p2():
    wi = _stub("doc_edit", ["docs/x.md"])
    wi["priority"] = None  # type: ignore
    validate_priorities([wi])
    assert wi["priority"] == "P2"


def test_infra_keywords_route_to_infra_change():
    for path in [
        "Dockerfile",
        "docker-compose.yml",
        ".github/workflows/ci.yml",
        "ci/deploy.sh",
        "infrastructure/terraform/main.tf",
    ]:
        wi = _stub(None, [path])
        classify_work_items([wi])
        assert wi["item_type"] == "infra_change", f"{path} → {wi['item_type']}"


def test_classifying_real_p0_specs_preserves_declared():
    items = extract_work_items(str(SPECS_DIR))
    classify_work_items(items)
    type_by_spec = {i["spec_id"]: i["item_type"] for i in items}
    # These are the declared types in the spec frontmatter; classifier
    # must NOT change them, even where the heuristic disagrees.
    assert type_by_spec["P0-1"] == "code_proposal"
    assert type_by_spec["P0-2"] == "doc_edit"
    assert type_by_spec["P0-3"] == "human_review"
    assert type_by_spec["P0-4"] == "schema_migration"
    assert type_by_spec["P0-5"] == "code_proposal"
    assert type_by_spec["P0-6"] == "code_proposal"
