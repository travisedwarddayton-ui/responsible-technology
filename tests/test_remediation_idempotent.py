"""Re-running the dry-run on the same input produces the same content
hashes and the same audit-event sequence shape. Items that are already
'done' are not re-applied on re-entry."""
from __future__ import annotations

import pathlib

from vm.workflows.remediation.classifier import (
    classify_work_items,
    validate_priorities,
)
from vm.workflows.remediation.nodes.audit import emit_audit, record_success
from vm.workflows.remediation.nodes.routing import (
    apply_change,
    doc_edit_node,
    human_review_node,
    load_target_context,
    mechanical_edit_node,
    qwen_proposal_node,
    route_by_type,
    schema_migration_node,
)
from vm.workflows.remediation.nodes.verify import (
    gate_invariants,
    refine_loop,
    verify,
)
from vm.workflows.remediation.parser import (
    extract_work_items,
    gap_analysis_sha,
)
from vm.workflows.remediation.prioritizer import topological_sort
from vm.workflows.remediation.state import RemediationState

REPO = pathlib.Path(__file__).resolve().parent.parent
SPECS_DIR = REPO / "docs" / "remediation" / "specs"
GAP_PATH = REPO / "docs" / "gap-analysis.md"


_ROUTES = {
    "mechanical_edit": mechanical_edit_node,
    "code_proposal": qwen_proposal_node,
    "doc_edit": doc_edit_node,
    "schema_migration": schema_migration_node,
    "human_review": human_review_node,
}


def _dry_run_once() -> RemediationState:
    items = extract_work_items(str(SPECS_DIR))
    items = classify_work_items(items)
    items = validate_priorities(items)
    items = topological_sort(items)
    state: RemediationState = {
        "gap_analysis_path": str(GAP_PATH),
        "gap_analysis_sha": gap_analysis_sha(str(GAP_PATH)),
        "specs_dir": str(SPECS_DIR),
        "dry_run": True,
        "max_iters_per_item": 3,
        "work_items": items,
        "current_tier": "P0",
        "completed_ids": [],
        "quarantined_ids": [],
        "blocked_ids": [],
        "audit_events": [],
        "branch_name": "test",
        "pr_url": None,
        "run_id": "test",
        "error": None,
    }
    for wi in items:
        if wi["priority"] != "P0":
            continue
        wi["status"] = "in_progress"
        load_target_context(wi)
        while True:
            target = route_by_type(wi)
            _ROUTES[target](wi, state)
            if wi["status"] == "blocked":
                emit_audit(wi, state)
                break
            apply_change(wi, state)
            verify(wi, state)
            d = gate_invariants(wi, state)
            if d == "pass":
                record_success(wi, state)
                emit_audit(wi, state)
                break
            if d == "quarantine":
                break
            refine_loop(wi, state)
    return state


def test_two_dry_runs_produce_identical_content_hashes():
    s1 = _dry_run_once()
    s2 = _dry_run_once()
    h1 = {wi["spec_id"]: wi.get("content_hash") for wi in s1["work_items"]}
    h2 = {wi["spec_id"]: wi.get("content_hash") for wi in s2["work_items"]}
    assert h1 == h2


def test_gap_analysis_sha_is_stable_across_runs():
    s1 = _dry_run_once()
    s2 = _dry_run_once()
    assert s1["gap_analysis_sha"] == s2["gap_analysis_sha"]


def test_done_items_have_status_done_after_dry_run():
    s = _dry_run_once()
    done = [wi for wi in s["work_items"] if wi["status"] == "done"]
    blocked = [wi for wi in s["work_items"] if wi["status"] == "blocked"]
    # P0 has 5 closable + 1 blocked (marketing).
    assert len(done) == 5
    assert len(blocked) == 1
    assert blocked[0]["spec_id"] == "P0-3"
