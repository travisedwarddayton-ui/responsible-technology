"""After max_iters_per_item failed refines, gate_invariants returns
'quarantine'. The item must end up in 'quarantined' status with a
quarantine_reason."""
from __future__ import annotations

from vm.workflows.remediation.nodes.audit import quarantine
from vm.workflows.remediation.nodes.verify import gate_invariants, refine_loop
from vm.workflows.remediation.state import RemediationState, WorkItem


def _failing_item() -> WorkItem:
    return {
        "id": "x", "spec_id": "T-Q", "gap_section": "test",
        "priority": "P0", "item_type": "code_proposal",
        "affected_files": [], "affected_tests": [],
        "spec_path": "", "spec_md": "",
        "acceptance_criteria": [], "invariants": [],
        "blocked_by": [], "status": "in_progress",
        "attempts": 0, "history": [],
        "content_hash": None,
        "verify_plan": {"verify_stages": []},
        "verify_report": {"passed": False, "reason": "synthetic fail"},
        "quarantine_reason": None,
    }


def test_quarantine_after_max_iters():
    state: RemediationState = {"dry_run": True, "max_iters_per_item": 3}
    wi = _failing_item()
    for i in range(3):
        d = gate_invariants(wi, state)
        assert d == "refine", f"attempt {i}: expected 'refine', got {d!r}"
        refine_loop(wi, state)
    d = gate_invariants(wi, state)
    assert d == "quarantine"
    quarantine(wi, state)
    assert wi["status"] == "quarantined"
    assert wi["quarantine_reason"] == "synthetic fail"


def test_pass_short_circuits_no_refine():
    state: RemediationState = {"dry_run": True, "max_iters_per_item": 3}
    wi = _failing_item()
    wi["verify_report"] = {"passed": True}
    assert gate_invariants(wi, state) == "pass"


def test_attempts_counter_increments_each_refine():
    state: RemediationState = {"dry_run": True, "max_iters_per_item": 5}
    wi = _failing_item()
    for expected in (1, 2, 3, 4, 5):
        refine_loop(wi, state)
        assert wi["attempts"] == expected
