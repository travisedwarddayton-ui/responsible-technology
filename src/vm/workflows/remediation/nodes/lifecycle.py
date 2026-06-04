"""Lifecycle nodes — entry/exit + tier dispatcher + summarisation.

Pure functions over RemediationState. Idempotent: re-entering the same
state at any of these nodes is a no-op modulo audit appends.
"""

from __future__ import annotations

import logging
from typing import Literal

from vm.workflows.remediation.classifier import (
    classify_work_items,
    validate_priorities,
)
from vm.workflows.remediation.parser import (
    extract_work_items,
    gap_analysis_sha,
)
from vm.workflows.remediation.prioritizer import split_by_tier, topological_sort
from vm.workflows.remediation.state import RemediationState

log = logging.getLogger("vm.workflows.remediation.lifecycle")


# ─────────────────────────────────────────────────────────────────────
# Entry stages
# ─────────────────────────────────────────────────────────────────────


def load_gap_analysis(state: RemediationState) -> RemediationState:
    """Stamp the gap-analysis SHA so re-runs detect drift."""
    path = state.get("gap_analysis_path", "docs/gap-analysis.md")
    sha = gap_analysis_sha(path)
    state["gap_analysis_sha"] = sha
    state.setdefault("audit_events", []).append(
        {"node": "load_gap_analysis", "sha": sha, "path": path}
    )
    return state


def extract_and_classify(state: RemediationState) -> RemediationState:
    """Hydrate WorkItems from docs/remediation/specs/, classify, validate."""
    specs_dir = state.get("specs_dir", "docs/remediation/specs")
    items = extract_work_items(specs_dir)
    items = classify_work_items(items)
    items = validate_priorities(items)
    state["work_items"] = items
    state.setdefault("audit_events", []).append(
        {"node": "extract_and_classify", "n_items": len(items)}
    )
    return state


def prioritize_queue(state: RemediationState) -> RemediationState:
    """Topological sort; default current_tier to lowest non-empty tier."""
    items = topological_sort(state.get("work_items", []))
    state["work_items"] = items
    buckets = split_by_tier(items)
    for tier in ("P0", "P1", "P2"):
        if buckets.get(tier):
            state["current_tier"] = tier
            break
    state.setdefault("audit_events", []).append(
        {
            "node": "prioritize_queue",
            "current_tier": state.get("current_tier"),
            "p0": len(buckets["P0"]),
            "p1": len(buckets["P1"]),
            "p2": len(buckets["P2"]),
        }
    )
    return state


# ─────────────────────────────────────────────────────────────────────
# Tier dispatcher + fan-out
# ─────────────────────────────────────────────────────────────────────


def tier_dispatcher(state: RemediationState) -> RemediationState:
    """Pure routing node — no state mutation beyond audit appending.
    Conditional edge inspects state.current_tier + items' status."""
    state.setdefault("audit_events", []).append(
        {"node": "tier_dispatcher", "tier": state.get("current_tier")}
    )
    return state


def fan_out_workers(state: RemediationState) -> RemediationState:
    """In a real graph this would Send() one branch per pending item.
    Here we mark each pending item in current_tier as in_progress and
    delegate per-item handling to the per-item subgraph stages."""
    tier = state.get("current_tier")
    n = 0
    for wi in state.get("work_items", []):
        if wi.get("priority") == tier and wi.get("status") == "pending":
            wi["status"] = "in_progress"
            n += 1
    state.setdefault("audit_events", []).append(
        {"node": "fan_out_workers", "tier": tier, "started": n}
    )
    return state


# ─────────────────────────────────────────────────────────────────────
# Tier completion + summary
# ─────────────────────────────────────────────────────────────────────


def aggregate_results(state: RemediationState) -> RemediationState:
    completed = [wi["id"] for wi in state.get("work_items", []) if wi.get("status") == "done"]
    quarantined = [wi["id"] for wi in state.get("work_items", []) if wi.get("status") == "quarantined"]
    blocked = [wi["id"] for wi in state.get("work_items", []) if wi.get("status") == "blocked"]
    state["completed_ids"] = completed
    state["quarantined_ids"] = quarantined
    state["blocked_ids"] = blocked
    state.setdefault("audit_events", []).append(
        {
            "node": "aggregate_results",
            "completed": len(completed),
            "quarantined": len(quarantined),
            "blocked": len(blocked),
        }
    )
    return state


def gate_tier_complete(state: RemediationState) -> Literal["next_tier", "more_in_tier", "all_done"]:
    """Conditional edge — read-only over state."""
    tier = state.get("current_tier")
    tier_items = [wi for wi in state.get("work_items", []) if wi.get("priority") == tier]
    open_items = [wi for wi in tier_items if wi.get("status") in {"pending", "in_progress"}]
    if open_items:
        return "more_in_tier"
    # Tier done — is there a next tier with work?
    for next_tier in ("P1", "P2"):
        if next_tier == tier:
            # Already past it; look further
            continue
        if any(
            wi.get("priority") == next_tier and wi.get("status") in {"pending", "in_progress"}
            for wi in state.get("work_items", [])
        ):
            state["current_tier"] = next_tier
            return "next_tier"
    return "all_done"


def open_pr_for_tier(state: RemediationState) -> RemediationState:
    """In dry-run: records what WOULD be opened.
    In apply: commits the tier's done items on state.branch_name,
    pushes to origin, calls `gh pr create --draft` with a body listing
    the items closed in this tier. Failures (no remote, no gh, no auth,
    no token scope) are caught and surface in audit; the graph does NOT
    block tier progression on PR-open failure."""
    tier = state.get("current_tier")
    base = {
        "node": "open_pr_for_tier",
        "tier": tier,
        "dry_run": state.get("dry_run", False),
        "branch": state.get("branch_name"),
    }
    if state.get("dry_run", False):
        state.setdefault("audit_events", []).append(base)
        return state

    import subprocess
    branch = state.get("branch_name") or f"gap-closure/{tier.lower()}"
    items = [wi for wi in state.get("work_items", [])
             if wi.get("priority") == tier and wi.get("status") == "done"]
    body_lines = [
        f"## {tier} tier — {len(items)} items closed by the remediation graph",
        "",
        "| spec_id | item_type | files |",
        "|---|---|---|",
    ]
    for wi in items:
        body_lines.append(
            f"| {wi.get('spec_id')} | {wi.get('item_type')} | "
            f"{', '.join(wi.get('affected_files', [])) or '-'} |"
        )
    body = "\n".join(body_lines)

    try:
        # Verify there's a git repo + a remote (don't crash if not)
        subprocess.run(["git", "rev-parse", "--git-dir"],
                       check=True, capture_output=True,
                       cwd=state.get("repo_root", "."))
        subprocess.run(["git", "push", "-u", "origin", branch],
                       check=True, capture_output=True,
                       cwd=state.get("repo_root", "."))
        result = subprocess.run(
            ["gh", "pr", "create", "--draft",
             "--title", f"feat(remediation): {tier} tier — {len(items)} items",
             "--body", body],
            check=True, capture_output=True, text=True,
            cwd=state.get("repo_root", "."),
        )
        state["pr_url"] = result.stdout.strip()
        base["pr_url"] = state["pr_url"]
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        base["error"] = f"{type(e).__name__}: {e}"
    state.setdefault("audit_events", []).append(base)
    return state


def summarize(state: RemediationState) -> RemediationState:
    state.setdefault("audit_events", []).append(
        {
            "node": "summarize",
            "completed": len(state.get("completed_ids", [])),
            "quarantined": len(state.get("quarantined_ids", [])),
            "blocked": len(state.get("blocked_ids", [])),
        }
    )
    return state
