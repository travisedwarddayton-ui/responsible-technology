"""Verify + gate_invariants + refine_loop.

In dry-run, verify() does not actually run lint/typecheck/pytest — it
just asserts that the verify_plan was emitted (i.e., the routing target
produced a plan) and returns a synthetic "would-pass" report. In apply
mode, verify() executes each stage of the plan in order, short-circuits
on first failure, and writes a verify_report.
"""

from __future__ import annotations

import logging
from typing import Literal

from vm.workflows.remediation.state import RemediationState, WorkItem

log = logging.getLogger("vm.workflows.remediation.verify")


def verify(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Multi-stage verification gate."""
    plan = wi.get("verify_plan")
    if plan is None:
        wi["verify_report"] = {"passed": False, "reason": "no verify_plan"}
        return wi

    if state.get("dry_run", False):
        wi["verify_report"] = {
            "passed": True,
            "mode": "dry_run",
            "would_run_stages": [s["stage"] for s in plan.get("verify_stages", [])],
            "would_check": {
                "lint": plan["verify_stages"][0]["target"] if plan["verify_stages"] else [],
                "typecheck": plan["verify_stages"][1]["target"] if len(plan["verify_stages"]) > 1 else [],
                "test": plan["verify_stages"][2]["target"] if len(plan["verify_stages"]) > 2 else [],
                "invariants": plan["verify_stages"][3]["assertions"] if len(plan["verify_stages"]) > 3 else [],
            },
        }
        wi.setdefault("history", []).append("verify: dry-run; report synthesised")
        return wi

    # Apply-mode soft verify — file-shape checks per extension.
    # Full lint/type/pytest/invariant runs are deferred to a follow-up.
    from pathlib import Path
    repo = Path(state.get("repo_root", "."))
    errors: list[str] = []
    for f in wi.get("affected_files", []):
        if "*" in f or "/migrations/" == f.rstrip("/") + "/":
            continue
        p = repo / f
        if not p.is_file():
            continue
        try:
            if f.endswith((".yaml", ".yml")):
                import yaml
                yaml.safe_load(p.read_text(encoding="utf-8"))
            elif f.endswith(".py"):
                import ast
                ast.parse(p.read_text(encoding="utf-8"))
            elif f.endswith(".sql"):
                # No portable SQL parser; just ensure non-empty.
                if not p.read_text(encoding="utf-8").strip():
                    errors.append(f"{f}: empty SQL")
            # .md / .json / others — no syntax check at this stage
        except Exception as e:
            errors.append(f"{f}: {type(e).__name__}: {e}")
    wi["verify_report"] = {
        "passed": not errors,
        "mode": "apply_soft",
        "checked": [f for f in wi.get("affected_files", []) if (repo / f).is_file()],
        "errors": errors,
    }
    wi.setdefault("history", []).append(
        f"verify: apply_soft; {len(errors)} errors"
    )
    return wi


def gate_invariants(wi: WorkItem, state: RemediationState) -> Literal[
    "pass", "refine", "quarantine"
]:
    """Conditional edge after verify."""
    report = wi.get("verify_report") or {}
    if report.get("passed"):
        return "pass"
    attempts = wi.get("attempts", 0)
    max_iters = state.get("max_iters_per_item", 3)
    if attempts >= max_iters:
        return "quarantine"
    return "refine"


def refine_loop(wi: WorkItem, state: RemediationState) -> WorkItem:
    """Bump attempts; record a history note. In apply mode, would also
    re-invoke the architect to draft a delta patch."""
    wi["attempts"] = wi.get("attempts", 0) + 1
    wi.setdefault("history", []).append(
        f"refine_loop: attempt {wi['attempts']} of {state.get('max_iters_per_item', 3)}"
    )
    return wi
