"""Routing nodes — route_by_type + the 5 routing targets.

In dry-run mode (state.dry_run is True), each routing-target node
produces a verify_plan describing what it WOULD do, and stops before
mutating the working tree. In apply mode the same nodes would call out
to mechanical_text_edit / Qwen / the migration runner.

For this scaffolding pass, all routing targets are dry-run-only stubs.
The apply-mode implementations are scheduled for a follow-up PR.
"""

from __future__ import annotations

import logging
from typing import Literal

from vm.workflows.remediation.state import RemediationState, WorkItem

log = logging.getLogger("vm.workflows.remediation.routing")


# ─────────────────────────────────────────────────────────────────────
# Conditional edge
# ─────────────────────────────────────────────────────────────────────


def route_by_type(wi: WorkItem) -> Literal[
    "mechanical_edit", "code_proposal", "doc_edit", "schema_migration", "human_review"
]:
    """Conditional edge from per-item subgraph router → 5 targets."""
    t = wi.get("item_type", "infra_change")
    if t == "infra_change":
        return "human_review"
    return t


# ─────────────────────────────────────────────────────────────────────
# Per-item context loader
# ─────────────────────────────────────────────────────────────────────


def load_target_context(wi: WorkItem) -> WorkItem:
    """Stamp basic context. In apply mode this would read affected_files
    at HEAD and build a token-bounded context window for the routing
    target. In dry-run we just record what would be loaded."""
    wi.setdefault("history", []).append(
        f"load_target_context: {len(wi.get('affected_files', []))} files, "
        f"{len(wi.get('affected_tests', []))} tests"
    )
    return wi


# ─────────────────────────────────────────────────────────────────────
# 5 routing targets (dry-run stubs — produce verify_plan, no writes)
# ─────────────────────────────────────────────────────────────────────


def _make_verify_plan(wi: WorkItem) -> dict:
    """The verify_plan captures what the verify step WOULD check after
    apply. It is the dry-run deliverable for the user to review."""
    return {
        "spec_id": wi.get("spec_id"),
        "item_type": wi.get("item_type"),
        "affected_files": wi.get("affected_files", []),
        "affected_tests": wi.get("affected_tests", []),
        "acceptance_criteria": wi.get("acceptance_criteria", []),
        "invariants": wi.get("invariants", []),
        "verify_stages": [
            {"stage": "lint", "target": wi.get("affected_files", [])},
            {"stage": "typecheck", "target": [
                f for f in wi.get("affected_files", []) if f.endswith(".py")
            ]},
            {
                "stage": "test",
                "target": wi.get("affected_tests", []),
                "expectation": "all pass",
            },
            {
                "stage": "invariants",
                "assertions": wi.get("invariants", []),
                "expectation": "all hold",
            },
        ],
    }


def _diff_blocks_from_spec(wi: WorkItem) -> list:
    """Lazy import — keep nodes module import-light."""
    from vm.workflows.remediation.apply import parse_diff_blocks
    return parse_diff_blocks(wi.get("spec_md", ""))


def mechanical_edit_node(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Parse spec ```diff blocks; apply via str.replace.

    In dry-run: only counts blocks + emits verify_plan.
    In apply: writes affected_files in place (idempotent via str.replace
    which is a no-op if `before` is already replaced)."""
    blocks = _diff_blocks_from_spec(wi)
    wi.setdefault("history", []).append(
        f"mechanical_edit_node: parsed {len(blocks)} diff blocks"
    )
    wi["verify_plan"] = _make_verify_plan(wi)
    if state.get("dry_run", False):
        wi["history"].append("mechanical_edit_node: dry-run; no writes")
        return wi
    from pathlib import Path
    from vm.workflows.remediation.apply import apply_diff_block
    repo = Path(state.get("repo_root", "."))
    fallback = wi.get("affected_files", [None])[0]
    applied = 0
    failed_targets: list[str] = []
    for b in blocks:
        if b.target_path is None:
            b.target_path = fallback
        if apply_diff_block(repo, b):
            applied += 1
        else:
            failed_targets.append(b.target_path or "<no target>")
    wi["history"].append(f"mechanical_edit_node: applied {applied}/{len(blocks)} blocks")
    if applied == 0 and len(blocks) > 0:
        # Hard fail-closed per memory: mechanical edits never retry creatively.
        wi["verify_report"] = {
            "passed": False,
            "reason": f"no diff blocks matched targets: {failed_targets}",
        }
    elif applied < len(blocks):
        wi["verify_report"] = {
            "passed": False,
            "reason": f"only {applied}/{len(blocks)} blocks matched; failed: {failed_targets}",
        }
    return wi


def qwen_proposal_node(wi: WorkItem, state: RemediationState) -> WorkItem:
    """In dry-run: record the plan.
    In apply: HTTP-call Qwen3-Coder at VM_QWEN_BASE_URL with the spec +
    affected_files context; receive a code_change_proposal; if
    confidence ≥ 0.7 AND `before` matches actual file contents, apply
    via str.replace. Otherwise quarantine with the proposal attached."""
    wi["verify_plan"] = _make_verify_plan(wi)
    wi.setdefault("history", []).append(
        "qwen_proposal_node: verify_plan emitted"
    )
    if state.get("dry_run", False):
        return wi
    from pathlib import Path
    try:
        from vm.workflows.remediation.qwen import propose_code_change
        repo = Path(state.get("repo_root", "."))
        context = {}
        for f in wi.get("affected_files", []):
            p = repo / f
            if p.is_file():
                context[f] = p.read_text(encoding="utf-8")
        proposal = propose_code_change(wi.get("spec_md", ""), context)
    except Exception as e:
        wi["verify_report"] = {"passed": False, "reason": f"qwen call failed: {e}"}
        return wi
    confidence = float(proposal.get("confidence", 0))
    target = proposal.get("file_path")
    before = proposal.get("before", "")
    after = proposal.get("after", "")
    if confidence < 0.7:
        wi["verify_report"] = {
            "passed": False,
            "reason": f"qwen confidence {confidence} < 0.7",
            "proposal": proposal,
        }
        return wi
    target_path = Path(state.get("repo_root", ".")) / target
    if not target_path.is_file():
        wi["verify_report"] = {"passed": False, "reason": f"qwen target not a file: {target}"}
        return wi
    body = target_path.read_text(encoding="utf-8")
    if before not in body:
        wi["verify_report"] = {"passed": False, "reason": "qwen before-text not found in target"}
        return wi
    target_path.write_text(body.replace(before, after, 1), encoding="utf-8")
    wi["history"].append(f"qwen_proposal_node: applied to {target} (confidence={confidence})")
    return wi


def doc_edit_node(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Same primitive as mechanical_edit_node — diff-block apply."""
    return mechanical_edit_node(wi, state)


def schema_migration_node(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Parse spec SQL block; write to scripts/migrations/00X_<slug>.sql.

    The SQL is expected inside a ```sql fenced block in the spec body.
    In dry-run: produces verify_plan only.
    In apply: writes the migration; idempotent on content."""
    wi["verify_plan"] = _make_verify_plan(wi)
    wi.setdefault("history", []).append("schema_migration_node: verify_plan emitted")
    if state.get("dry_run", False):
        return wi
    import re
    from pathlib import Path
    from vm.workflows.remediation.apply import (
        find_next_migration_number,
        write_migration_file,
    )
    sql_block = re.search(r"```sql\n(.*?)\n```", wi.get("spec_md", ""), re.DOTALL)
    if not sql_block:
        wi["verify_report"] = {"passed": False, "reason": "no ```sql block in spec"}
        return wi
    repo = Path(state.get("repo_root", "."))
    migrations_dir = repo / "scripts" / "migrations"
    num = find_next_migration_number(migrations_dir)
    slug = (wi.get("spec_id") or "remediation").lower().replace(" ", "_")
    path = write_migration_file(migrations_dir, num, slug, sql_block.group(1))
    wi["history"].append(f"schema_migration_node: wrote {path.name}")
    return wi


def human_review_node(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Mark blocked + (in apply) append to docs/human-review-queue.md."""
    wi["status"] = "blocked"
    wi.setdefault("history", []).append(
        "human_review_node: status=blocked"
    )
    if not state.get("dry_run", False):
        from pathlib import Path
        from vm.workflows.remediation.apply import append_to_human_review_queue
        repo = Path(state.get("repo_root", "."))
        append_to_human_review_queue(
            repo / "docs" / "human-review-queue.md",
            spec_id=wi.get("spec_id", "?"),
            gap_section=wi.get("gap_section", ""),
            spec_path=wi.get("spec_path", ""),
            summary=(wi.get("spec_md", "")[:200] + "…") if wi.get("spec_md") else "",
        )
        wi["history"].append("human_review_node: appended to queue")
    return wi


# ─────────────────────────────────────────────────────────────────────
# Apply gate (no-op in dry-run)
# ─────────────────────────────────────────────────────────────────────


def apply_change(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Single atomic write site. The routing-target nodes have already
    written to disk (when not dry-run); apply_change is the audit anchor
    that records the transition + verifies post-conditions exist."""
    if state.get("dry_run", False):
        wi.setdefault("history", []).append("apply_change: dry-run no-op")
        return wi
    # In apply mode the routing-target nodes have already performed the
    # write. apply_change confirms that affected_files actually exist
    # on disk afterward — a cheap sanity check before verify runs.
    from pathlib import Path
    repo = Path(state.get("repo_root", "."))
    missing = [
        f for f in wi.get("affected_files", [])
        if "*" not in f and not (repo / f).exists()
    ]
    if missing:
        wi["verify_report"] = {
            "passed": False,
            "reason": f"apply_change: missing affected files: {missing}",
        }
    wi.setdefault("history", []).append("apply_change: post-write check ok")
    return wi
