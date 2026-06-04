"""Validate and refine WorkItem.item_type / priority.

The parser populates these from spec frontmatter. classify_work_items()
double-checks against affected_files heuristics and falls back to
infra_change (the safest default → human_review) for ambiguous cases.
"""

from __future__ import annotations

from pathlib import Path

from vm.workflows.remediation.state import ItemType, WorkItem


# Path-pattern → item_type heuristics. The frontmatter wins; this is
# only used to flag mismatches.
def _heuristic_item_type(affected_files: list[str]) -> ItemType:
    if not affected_files:
        return "infra_change"

    has_py = any(f.endswith(".py") for f in affected_files)
    has_sql = any(f.endswith(".sql") or "/migrations/" in f for f in affected_files)
    has_md = any(f.endswith(".md") for f in affected_files)
    has_yaml = any(f.endswith((".yaml", ".yml")) for f in affected_files)
    has_infra = any(
        kw in f.lower()
        for f in affected_files
        for kw in ("dockerfile", "compose", "terraform", ".github/", "ci/")
    )

    if has_infra:
        return "infra_change"
    if has_sql:
        return "schema_migration"
    if has_py:
        return "code_proposal"
    if has_md or has_yaml:
        return "doc_edit"
    return "infra_change"


def classify_work_items(items: list[WorkItem]) -> list[WorkItem]:
    """For each item, confirm item_type or flag a heuristic mismatch.

    A mismatch does NOT override the frontmatter — it appends a history
    entry so a human can audit the disagreement.
    """
    for wi in items:
        declared = wi.get("item_type")
        if not declared:
            wi["item_type"] = _heuristic_item_type(wi.get("affected_files", []))
            wi.setdefault("history", []).append(
                f"classifier: item_type not declared; inferred {wi['item_type']}"
            )
            continue
        guess = _heuristic_item_type(wi.get("affected_files", []))
        if guess != declared and declared != "human_review":
            wi.setdefault("history", []).append(
                f"classifier: declared={declared}, heuristic={guess} (kept declared)"
            )
    return items


def validate_priorities(items: list[WorkItem]) -> list[WorkItem]:
    """Ensure every item has P0|P1|P2; default to P2 (slowest)."""
    for wi in items:
        if wi.get("priority") not in {"P0", "P1", "P2"}:
            wi["priority"] = "P2"
            wi.setdefault("history", []).append(
                "classifier: priority unset; defaulted to P2"
            )
    return items
