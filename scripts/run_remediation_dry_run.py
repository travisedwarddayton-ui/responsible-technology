#!/usr/bin/env python3
"""Dry-run the remediation graph against the current gap analysis.

Usage:
    PYTHONPATH=src python scripts/run_remediation_dry_run.py

Reads:
    docs/gap-analysis.md
    docs/remediation/specs/*.md

Writes:
    docs/remediation/dry-run-p0-report.md   (the deliverable)
    (no other files touched; verify the working tree afterwards.)
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

from vm.workflows.remediation.nodes.lifecycle import (
    aggregate_results,
    extract_and_classify,
    fan_out_workers,
    gate_tier_complete,
    load_gap_analysis,
    open_pr_for_tier,
    prioritize_queue,
    summarize,
    tier_dispatcher,
)
from vm.workflows.remediation.state import RemediationState

try:
    import langgraph  # noqa: F401
    from vm.workflows.remediation import build_remediation_graph
    _HAS_LANGGRAPH = True
except ImportError:
    build_remediation_graph = None  # type: ignore[assignment]
    _HAS_LANGGRAPH = False


def _initial_state() -> RemediationState:
    return {
        "gap_analysis_path": "docs/gap-analysis.md",
        "specs_dir": "docs/remediation/specs",
        "dry_run": True,
        "max_iters_per_item": 3,
        "work_items": [],
        "current_tier": "P0",
        "completed_ids": [],
        "quarantined_ids": [],
        "blocked_ids": [],
        "audit_events": [],
        "branch_name": "gap-closure/p0-dry-run",
        "pr_url": None,
        "run_id": dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ"),
        "error": None,
    }


# Baseline coverage from docs/gap-analysis.md executive summary
# (counts come from the last published gap analysis; the delta below
# shows what each tier would close).
_BASELINE = {"covered": 66, "partial": 15, "missing": 21, "deferred": 7}


def _predicted_delta(by_tier: dict) -> dict:
    """Heuristic coverage delta per tier — applies the spec frontmatter
    gap_section to a closure model:
      - code_proposal / mechanical_edit / schema_migration items
        close MISSING gaps (move ❌ → ✅).
      - doc_edit items close PARTIAL gaps (move 🟡 → ✅).
      - human_review items do NOT change the matrix (still blocked).
    """
    deltas = {"P0": {"missing→covered": 0, "partial→covered": 0, "blocked": 0},
              "P1": {"missing→covered": 0, "partial→covered": 0, "blocked": 0},
              "P2": {"missing→covered": 0, "partial→covered": 0, "blocked": 0}}
    for tier, items in by_tier.items():
        for wi in items:
            t = wi.get("item_type")
            if t in ("code_proposal", "mechanical_edit", "schema_migration"):
                deltas[tier]["missing→covered"] += 1
            elif t == "doc_edit":
                deltas[tier]["partial→covered"] += 1
            elif t in ("human_review", "infra_change"):
                deltas[tier]["blocked"] += 1
    return deltas


def _render_coverage_delta(by_tier: dict) -> list[str]:
    out: list[str] = []
    out.append("\n## Predicted coverage delta\n")
    out.append("Baseline (from docs/gap-analysis.md):")
    out.append(
        f"- ✅ {_BASELINE['covered']} covered · "
        f"🟡 {_BASELINE['partial']} partial · "
        f"❌ {_BASELINE['missing']} missing · "
        f"🅳 {_BASELINE['deferred']} deferred"
    )
    out.append("")
    cur = dict(_BASELINE)
    deltas = _predicted_delta(by_tier)
    out.append("| After tier | ✅ | 🟡 | ❌ | 🅳 | items applied | items blocked |")
    out.append("|---|---:|---:|---:|---:|---:|---:|")
    for tier in ("P0", "P1", "P2"):
        d = deltas[tier]
        cur["covered"] += d["missing→covered"] + d["partial→covered"]
        cur["missing"] -= d["missing→covered"]
        cur["partial"] -= d["partial→covered"]
        applied = d["missing→covered"] + d["partial→covered"]
        out.append(
            f"| {tier} | {cur['covered']} | {cur['partial']} | {cur['missing']} "
            f"| {cur['deferred']} | {applied} | {d['blocked']} |"
        )
    out.append("")
    out.append(
        f"Predicted at end of P2: "
        f"**{cur['covered']}/{cur['covered']+cur['partial']+cur['missing']+cur['deferred']} "
        f"items resolved** "
        f"({100*cur['covered']/max(1,cur['covered']+cur['partial']+cur['missing']+cur['deferred']):.0f}%) "
        f"+ {sum(d['blocked'] for d in deltas.values())} routed to human review."
    )
    return out


def _render_report(state: RemediationState) -> str:
    items = state.get("work_items", [])
    by_tier: dict[str, list] = {"P0": [], "P1": [], "P2": []}
    for wi in items:
        by_tier.setdefault(wi.get("priority", "P2"), []).append(wi)

    lines: list[str] = []
    lines.append("# Remediation dry-run report — P0\n")
    lines.append(f"**Run ID:** `{state['run_id']}`")
    lines.append(f"**Gap analysis SHA:** `{state.get('gap_analysis_sha', 'n/a')}`")
    lines.append(f"**Mode:** dry-run (no working-tree writes)\n")

    # Coverage delta (inserted immediately after the header)
    lines.extend(_render_coverage_delta(by_tier))

    # Summary table
    lines.append("## Summary\n")
    lines.append("| Tier | total | done | quarantined | blocked | pending |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for tier in ("P0", "P1", "P2"):
        bucket = by_tier.get(tier, [])
        n_done = sum(1 for wi in bucket if wi.get("status") == "done")
        n_q = sum(1 for wi in bucket if wi.get("status") == "quarantined")
        n_b = sum(1 for wi in bucket if wi.get("status") == "blocked")
        n_p = sum(1 for wi in bucket if wi.get("status") in ("pending", "in_progress"))
        lines.append(f"| {tier} | {len(bucket)} | {n_done} | {n_q} | {n_b} | {n_p} |")
    lines.append("")

    # Per-tier item detail
    for tier in ("P0", "P1", "P2"):
        bucket = by_tier.get(tier, [])
        if not bucket:
            continue
        lines.append(f"\n## {tier} items\n")
        for wi in bucket:
            lines.append(f"### {wi.get('spec_id')} — {wi.get('gap_section')}")
            lines.append("")
            lines.append(f"- **id:** `{wi.get('id')}`")
            lines.append(f"- **status:** `{wi.get('status')}`")
            lines.append(f"- **routed to:** `{wi.get('item_type')}`")
            lines.append(f"- **spec:** `{wi.get('spec_path')}`")
            lines.append(f"- **affected files:** {', '.join(wi.get('affected_files', [])) or 'none'}")
            lines.append(f"- **affected tests:** {', '.join(wi.get('affected_tests', [])) or 'none'}")
            lines.append(f"- **blocked_by:** {', '.join(wi.get('blocked_by', [])) or 'none'}")
            lines.append(f"- **acceptance criteria:** {len(wi.get('acceptance_criteria', []))} items")
            lines.append(f"- **invariants:** {len(wi.get('invariants', []))} items")
            plan = wi.get("verify_plan") or {}
            stages = plan.get("verify_stages", [])
            lines.append(f"- **verify plan:** {len(stages)} stages — "
                         f"{', '.join(s['stage'] for s in stages)}")
            report = wi.get("verify_report") or {}
            lines.append(f"- **dry-run verdict:** `{report.get('passed')}` "
                         f"(mode={report.get('mode')})")
            lines.append(f"- **history:**")
            for h in wi.get("history", []):
                lines.append(f"  - {h}")
            lines.append("")

    # Audit trail
    lines.append("\n## Audit events\n")
    lines.append("```json")
    lines.append(json.dumps(state.get("audit_events", []), indent=2, default=str))
    lines.append("```")

    return "\n".join(lines)


def _run_without_langgraph(state: RemediationState) -> RemediationState:
    """Mirror the graph topology by composing node functions directly.
    Identical dry-run output to the langgraph-compiled version."""
    # Inline a langgraph-free per-tier driver instead of importing
    # graph.py (which depends on langgraph).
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
    from vm.workflows.remediation.nodes.audit import (
        emit_audit,
        quarantine,
        record_success,
    )

    routing_targets = {
        "mechanical_edit": mechanical_edit_node,
        "code_proposal": qwen_proposal_node,
        "doc_edit": doc_edit_node,
        "schema_migration": schema_migration_node,
        "human_review": human_review_node,
    }

    def process_tier(state: RemediationState) -> RemediationState:
        tier = state.get("current_tier")
        for wi in state.get("work_items", []):
            if wi.get("priority") != tier or wi.get("status") != "in_progress":
                continue
            wi = load_target_context(wi)
            while True:
                tgt = route_by_type(wi)
                wi = routing_targets[tgt](wi, state)
                if wi.get("status") == "blocked":
                    emit_audit(wi, state)
                    break
                wi = apply_change(wi, state)
                wi = verify(wi, state)
                d = gate_invariants(wi, state)
                if d == "pass":
                    wi = record_success(wi, state)
                    emit_audit(wi, state)
                    break
                if d == "quarantine":
                    wi = quarantine(wi, state)
                    emit_audit(wi, state)
                    break
                wi = refine_loop(wi, state)
        state.setdefault("audit_events", []).append(
            {"node": "process_tier", "tier": tier}
        )
        return state

    state = load_gap_analysis(state)
    state = extract_and_classify(state)
    state = prioritize_queue(state)
    # Tier loop
    safety_counter = 0
    while True:
        safety_counter += 1
        if safety_counter > 10:
            raise RuntimeError("tier loop exceeded 10 iterations")
        state = tier_dispatcher(state)
        state = fan_out_workers(state)
        state = process_tier(state)
        state = aggregate_results(state)
        decision = gate_tier_complete(state)
        if decision == "all_done":
            break
        if decision == "next_tier":
            continue
        # more_in_tier — loop back to fan_out_workers via dispatcher
        continue
    state = open_pr_for_tier(state)
    state = summarize(state)
    return state


def main() -> int:
    state = _initial_state()
    if _HAS_LANGGRAPH:
        g = build_remediation_graph()
        out = g.invoke(state)
        state = dict(out)  # type: ignore[assignment]
    else:
        state = _run_without_langgraph(state)
        print("note: langgraph not installed; ran direct-composition path",
              file=sys.stderr)

    report = _render_report(state)
    out_path = Path("docs/remediation/dry-run-p0-report.md")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    print(f"wrote {out_path}", file=sys.stderr)
    print(
        f"items: {len(state.get('work_items', []))} "
        f"done: {len(state.get('completed_ids', []))} "
        f"quarantined: {len(state.get('quarantined_ids', []))} "
        f"blocked: {len(state.get('blocked_ids', []))}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
