"""Topological sort over blocked_by edges, stable on ties, robust to
unknown references and cycles."""
from __future__ import annotations

from vm.workflows.remediation.prioritizer import (
    split_by_tier,
    topological_sort,
)
from vm.workflows.remediation.state import WorkItem


def _item(id_: str, priority: str = "P0", blocked_by: list[str] | None = None) -> WorkItem:
    return {
        "id": id_,
        "spec_id": id_,
        "gap_section": "",
        "priority": priority,
        "item_type": "doc_edit",
        "affected_files": [],
        "affected_tests": [],
        "spec_path": "",
        "spec_md": "",
        "acceptance_criteria": [],
        "invariants": [],
        "blocked_by": blocked_by or [],
        "status": "pending",
        "attempts": 0,
        "history": [],
        "content_hash": None,
        "verify_plan": None,
        "verify_report": None,
        "quarantine_reason": None,
    }


def test_linear_chain_orders_dependencies_first():
    a, b, c = _item("a"), _item("b", blocked_by=["a"]), _item("c", blocked_by=["b"])
    out = topological_sort([c, b, a])
    assert [x["id"] for x in out] == ["a", "b", "c"]


def test_unknown_blocked_by_does_not_starve_the_item():
    a = _item("a", blocked_by=["does-not-exist"])
    out = topological_sort([a])
    assert [x["id"] for x in out] == ["a"]


def test_cycle_items_appear_at_end_with_history_note():
    a = _item("a", blocked_by=["b"])
    b = _item("b", blocked_by=["a"])
    out = topological_sort([a, b])
    # Neither has indegree 0 → both appear at the end via cycle-fallback.
    assert {x["id"] for x in out} == {"a", "b"}
    assert any("cycle" in h for h in a["history"])
    assert any("cycle" in h for h in b["history"])


def test_sort_is_deterministic_on_ties():
    items = [_item("c"), _item("a"), _item("b")]
    out1 = topological_sort(items)
    out2 = topological_sort([_item("c"), _item("a"), _item("b")])
    assert [x["id"] for x in out1] == [x["id"] for x in out2]


def test_split_by_tier_buckets_correctly():
    items = [
        _item("p0a", "P0"), _item("p0b", "P0"),
        _item("p1a", "P1"),
        _item("p2a", "P2"), _item("p2b", "P2"), _item("p2c", "P2"),
    ]
    buckets = split_by_tier(items)
    assert len(buckets["P0"]) == 2
    assert len(buckets["P1"]) == 1
    assert len(buckets["P2"]) == 3
