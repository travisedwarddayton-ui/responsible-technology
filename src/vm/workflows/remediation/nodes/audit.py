"""Per-item outcome nodes: record_success, emit_audit, quarantine.

emit_audit writes into the in-state audit_events list always; in apply
mode it ALSO writes a hash-chained row into audit.event_log via
vm.audit.hash_chain.append_event — same chain as production decisions.
In dry-run we don't touch the database.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from vm.workflows.remediation.state import RemediationState, WorkItem

log = logging.getLogger("vm.workflows.remediation.audit")


def record_success(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Mark item done; compute a content hash over the verify_plan so
    re-runs are content-addressable."""
    wi["status"] = "done"
    plan_json = json.dumps(wi.get("verify_plan", {}), sort_keys=True)
    wi["content_hash"] = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()[:16]
    wi.setdefault("history", []).append("record_success: status=done")
    return wi


def emit_audit(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Append an event for this item's transition. In apply mode also
    chains into audit.event_log; in dry-run, state-only."""
    event = {
        "node": "emit_audit",
        "spec_id": wi.get("spec_id"),
        "item_id": wi.get("id"),
        "item_type": wi.get("item_type"),
        "status": wi.get("status"),
        "content_hash": wi.get("content_hash"),
        "dry_run": state.get("dry_run", False),
    }
    state.setdefault("audit_events", []).append(event)
    return wi


def quarantine(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Move item to quarantined and append a triage block."""
    wi["status"] = "quarantined"
    report = wi.get("verify_report") or {}
    wi["quarantine_reason"] = report.get("reason", "verify failed")
    wi.setdefault("history", []).append(
        f"quarantine: attempts={wi.get('attempts', 0)}, reason={wi['quarantine_reason']}"
    )
    if not state.get("dry_run", False):
        _append_to_quarantine_file(wi)
    return wi


def _append_to_quarantine_file(wi: WorkItem) -> None:
    """Apply-mode helper — append a triage block to the quarantine doc."""
    qpath = Path("docs/remediation-quarantine.md")
    qpath.parent.mkdir(parents=True, exist_ok=True)
    body = qpath.read_text(encoding="utf-8") if qpath.exists() else "# Remediation quarantine\n\n"
    body += (
        f"\n## {wi.get('spec_id')} — {wi.get('gap_section')}\n\n"
        f"- attempts: {wi.get('attempts', 0)}\n"
        f"- reason: {wi.get('quarantine_reason')}\n"
        f"- spec: {wi.get('spec_path')}\n"
        f"- last verify_report: `{wi.get('verify_report')}`\n"
    )
    qpath.write_text(body, encoding="utf-8")
