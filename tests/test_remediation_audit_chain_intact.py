"""Every successful record_success → emit_audit pair produces a
well-formed audit event with the keys we rely on downstream."""
from __future__ import annotations

from vm.workflows.remediation.nodes.audit import emit_audit, record_success
from vm.workflows.remediation.state import RemediationState, WorkItem


def _ready_item() -> WorkItem:
    return {
        "id": "a", "spec_id": "T-A", "gap_section": "test",
        "priority": "P0", "item_type": "doc_edit",
        "affected_files": ["docs/x.md"], "affected_tests": [],
        "spec_path": "", "spec_md": "",
        "acceptance_criteria": [], "invariants": [],
        "blocked_by": [], "status": "in_progress",
        "attempts": 0, "history": [],
        "content_hash": None,
        "verify_plan": {"verify_stages": [{"stage": "lint"}]},
        "verify_report": {"passed": True},
        "quarantine_reason": None,
    }


def test_record_success_sets_content_hash():
    state: RemediationState = {"dry_run": True, "audit_events": []}
    wi = _ready_item()
    record_success(wi, state)
    assert wi["status"] == "done"
    assert wi["content_hash"]
    assert len(wi["content_hash"]) == 16


def test_emit_audit_appends_well_formed_event():
    state: RemediationState = {"dry_run": True, "audit_events": []}
    wi = _ready_item()
    record_success(wi, state)
    emit_audit(wi, state)
    assert len(state["audit_events"]) == 1
    ev = state["audit_events"][0]
    assert ev["node"] == "emit_audit"
    assert ev["spec_id"] == "T-A"
    assert ev["item_id"] == "a"
    assert ev["item_type"] == "doc_edit"
    assert ev["status"] == "done"
    assert ev["content_hash"] == wi["content_hash"]
    assert ev["dry_run"] is True


def test_content_hash_is_deterministic():
    state: RemediationState = {"dry_run": True}
    wi1 = _ready_item()
    wi2 = _ready_item()
    record_success(wi1, state)
    record_success(wi2, state)
    assert wi1["content_hash"] == wi2["content_hash"]


def test_content_hash_changes_when_verify_plan_changes():
    state: RemediationState = {"dry_run": True}
    wi1 = _ready_item()
    wi2 = _ready_item()
    wi2["verify_plan"] = {"verify_stages": [{"stage": "different"}]}
    record_success(wi1, state)
    record_success(wi2, state)
    assert wi1["content_hash"] != wi2["content_hash"]
