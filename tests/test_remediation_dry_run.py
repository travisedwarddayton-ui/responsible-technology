"""End-to-end dry-run against the live gap analysis + P0 specs.

This is the integration test for the remediation graph. It exercises
parse → classify → prioritize → fan-out → per-item subgraph →
aggregate → tier-complete gate → summarize against real input files."""
from __future__ import annotations

import pathlib

from vm.workflows.remediation.classifier import (
    classify_work_items,
    validate_priorities,
)
from vm.workflows.remediation.nodes.audit import (
    emit_audit,
    quarantine,
    record_success,
)
from vm.workflows.remediation.nodes.lifecycle import (
    aggregate_results,
    extract_and_classify,
    fan_out_workers,
    gate_tier_complete,
    load_gap_analysis,
    prioritize_queue,
    summarize,
    tier_dispatcher,
)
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
from vm.workflows.remediation.state import RemediationState

REPO = pathlib.Path(__file__).resolve().parent.parent

_ROUTES = {
    "mechanical_edit": mechanical_edit_node,
    "code_proposal": qwen_proposal_node,
    "doc_edit": doc_edit_node,
    "schema_migration": schema_migration_node,
    "human_review": human_review_node,
}


def _drive_dry_run(state: RemediationState) -> RemediationState:
    state = load_gap_analysis(state)
    state = extract_and_classify(state)
    state = prioritize_queue(state)
    for _ in range(10):
        state = tier_dispatcher(state)
        state = fan_out_workers(state)
        # process_tier inline
        for wi in state.get("work_items", []):
            if wi.get("priority") != state.get("current_tier"):
                continue
            if wi.get("status") != "in_progress":
                continue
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
                    quarantine(wi, state)
                    emit_audit(wi, state)
                    break
                refine_loop(wi, state)
        state = aggregate_results(state)
        if gate_tier_complete(state) == "all_done":
            break
    return summarize(state)


def _initial_state() -> RemediationState:
    return {
        "gap_analysis_path": str(REPO / "docs" / "gap-analysis.md"),
        "specs_dir": str(REPO / "docs" / "remediation" / "specs"),
        "dry_run": True,
        "max_iters_per_item": 3,
        "work_items": [],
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


def test_end_to_end_dry_run_closes_5_blocks_1_in_p0():
    out = _drive_dry_run(_initial_state())
    p0 = [wi for wi in out["work_items"] if wi["priority"] == "P0"]
    # P0 is invariant: 6 specs, 5 closable, 1 blocked (P0-3 marketing).
    assert len(p0) == 6
    done = [wi for wi in p0 if wi["status"] == "done"]
    blocked = [wi for wi in p0 if wi["status"] == "blocked"]
    assert len(done) == 5
    assert len(blocked) == 1
    assert blocked[0]["spec_id"] == "P0-3"


def test_audit_chain_has_one_entry_per_item_completion():
    out = _drive_dry_run(_initial_state())
    emit_events = [ev for ev in out["audit_events"] if ev["node"] == "emit_audit"]
    # One per work item that reached a terminal state (done OR blocked).
    terminal = [wi for wi in out["work_items"]
                if wi["status"] in ("done", "blocked", "quarantined")]
    assert len(emit_events) == len(terminal)


def test_all_done_p0_items_have_verify_plans():
    out = _drive_dry_run(_initial_state())
    for wi in out["work_items"]:
        if wi["status"] == "done":
            assert wi["verify_plan"], f"{wi['spec_id']}: missing verify_plan"
            assert wi["verify_report"]["passed"] is True
            assert wi["content_hash"]


def test_blocked_items_have_no_verify_plan_or_hash():
    out = _drive_dry_run(_initial_state())
    for wi in out["work_items"]:
        if wi["status"] == "blocked":
            assert wi["verify_plan"] is None
            assert wi["content_hash"] is None


def test_summarize_event_records_counts():
    out = _drive_dry_run(_initial_state())
    summ = [ev for ev in out["audit_events"] if ev["node"] == "summarize"]
    assert len(summ) == 1
    done = sum(1 for wi in out["work_items"] if wi["status"] == "done")
    blocked = sum(1 for wi in out["work_items"] if wi["status"] == "blocked")
    q = sum(1 for wi in out["work_items"] if wi["status"] == "quarantined")
    assert summ[0]["completed"] == done
    assert summ[0]["blocked"] == blocked
    assert summ[0]["quarantined"] == q


def test_dry_run_does_not_write_to_working_tree():
    """The only file the dry-run is allowed to touch is the report,
    which the runner writes. The graph itself must touch nothing."""
    import os
    pre = {p.stat().st_mtime for p in (REPO / "src").rglob("*.py")}
    _drive_dry_run(_initial_state())
    post = {p.stat().st_mtime for p in (REPO / "src").rglob("*.py")}
    assert pre == post, "dry-run mutated a source file"
