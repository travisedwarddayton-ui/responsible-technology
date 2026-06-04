"""infra_change / human_review items MUST exit via human_review_node
with status='blocked'. They MUST NEVER reach apply_change.

This is the single most important safety invariant of the remediation
graph — without it, the graph could autonomously mutate infrastructure."""
from __future__ import annotations

from vm.workflows.remediation.nodes.routing import (
    apply_change,
    human_review_node,
    route_by_type,
)
from vm.workflows.remediation.state import RemediationState, WorkItem


def _infra_item(item_type: str = "infra_change") -> WorkItem:
    return {
        "id": "i", "spec_id": "T-I", "gap_section": "AWS",
        "priority": "P2", "item_type": item_type,
        "affected_files": ["terraform/main.tf"],
        "affected_tests": [],
        "spec_path": "", "spec_md": "",
        "acceptance_criteria": [], "invariants": [],
        "blocked_by": [], "status": "in_progress",
        "attempts": 0, "history": [],
        "content_hash": None,
        "verify_plan": None, "verify_report": None,
        "quarantine_reason": None,
    }


def test_infra_change_routes_to_human_review():
    wi = _infra_item("infra_change")
    assert route_by_type(wi) == "human_review"


def test_human_review_item_marked_blocked_and_does_not_apply(tmp_path):
    """Apply mode is exercised against a tmp repo so the test does not
    pollute the working tree."""
    state: RemediationState = {"dry_run": False, "repo_root": str(tmp_path)}
    wi = _infra_item("infra_change")
    human_review_node(wi, state)
    assert wi["status"] == "blocked"
    queue = tmp_path / "docs" / "human-review-queue.md"
    assert queue.exists()
    assert "spec_id=T-I" in queue.read_text()


def test_apply_change_in_apply_mode_flags_missing_files():
    """apply_change is the post-write sanity check. If the routing
    target was supposed to create files and they're missing, it
    populates verify_report.passed=False (does not raise)."""
    state: RemediationState = {"dry_run": False, "repo_root": "/nonexistent"}
    wi = _infra_item("code_proposal")
    apply_change(wi, state)
    assert wi.get("verify_report") is not None
    assert wi["verify_report"]["passed"] is False
    assert "missing affected files" in wi["verify_report"]["reason"]


def test_apply_change_in_dry_run_is_noop():
    state: RemediationState = {"dry_run": True}
    wi = _infra_item("code_proposal")
    apply_change(wi, state)
    assert any("dry-run no-op" in h for h in wi["history"])
    assert wi.get("verify_report") is None
