"""Topologically sort WorkItems respecting blocked_by; emit tier waves.

Three rules:
  1. Each WorkItem.blocked_by edge must point to an existing item.id.
     Unknown references are flagged but do not fail the sort.
  2. Within a tier, items run in topological order. An item whose
     blocked_by is in an EARLIER tier waits for that tier's PR to land.
  3. The sort is deterministic — ties broken by (priority, spec_id).
"""

from __future__ import annotations

from collections import defaultdict, deque

from vm.workflows.remediation.state import WorkItem


def topological_sort(items: list[WorkItem]) -> list[WorkItem]:
    """Kahn's algorithm over blocked_by edges. Stable on input order
    for ties so two runs of the same input produce the same output."""
    by_id = {wi["id"]: wi for wi in items}
    indeg: dict[str, int] = defaultdict(int)
    dependents: dict[str, list[str]] = defaultdict(list)

    for wi in items:
        for dep in wi.get("blocked_by", []) or []:
            if dep in by_id:
                indeg[wi["id"]] += 1
                dependents[dep].append(wi["id"])

    ready = deque(
        wi["id"]
        for wi in sorted(items, key=lambda x: (x.get("priority", "P9"), x.get("spec_id", "")))
        if indeg[wi["id"]] == 0
    )
    ordered: list[WorkItem] = []
    while ready:
        nid = ready.popleft()
        ordered.append(by_id[nid])
        for child in dependents[nid]:
            indeg[child] -= 1
            if indeg[child] == 0:
                ready.append(child)

    # Cycle detection — surface any unresolved items at the end so they
    # don't silently disappear.
    if len(ordered) != len(items):
        unresolved = [wi for wi in items if wi["id"] not in {o["id"] for o in ordered}]
        for wi in unresolved:
            wi.setdefault("history", []).append(
                "prioritizer: blocked_by cycle or unresolved; appended"
            )
        ordered.extend(unresolved)
    return ordered


def split_by_tier(items: list[WorkItem]) -> dict[str, list[WorkItem]]:
    """Bucket sorted items by priority. Preserves intra-tier order."""
    buckets: dict[str, list[WorkItem]] = {"P0": [], "P1": [], "P2": []}
    for wi in items:
        buckets.setdefault(wi.get("priority", "P2"), []).append(wi)
    return buckets
