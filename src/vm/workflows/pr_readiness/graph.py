"""The three-phase self-engineering loop, as LangGraphs.

    Phase 1  build_plan_graph()  — node per deliverable; each runs the
                                    idempotent apply() (skips if check() passes)
    Phase 2  build_gap_graph()   — node per deliverable; each runs check() only;
                                    a final score node emits fidelity + gaps
    Phase 3  propose_amendments()— turn the Phase-2 gap list into manifest
                                    amendments. Committing them = editing
                                    manifest.DELIVERABLES → the graph regrows.

Both graphs are built from manifest.deliverables_in_order(), so the plan and
its measurement can never drift from each other — they share one source of
truth, the way the rules engine and rules-engine-architecture.md must agree.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langgraph.graph import END, StateGraph

from vm.workflows.pr_readiness.manifest import (
    DELIVERABLES,
    Ctx,
    Deliverable,
    deliverables_in_order,
)
from vm.workflows.pr_readiness.state import PRReadinessState

GOAL = (
    "Puerto Rico (US-PR) is technically ready as the first live jurisdiction: "
    "rules seeded + features backed + integrations live + legal cleared + promoted."
)


# ── node factories ─────────────────────────────────────────────────────────

def _plan_node(d: Deliverable, ctx: Ctx):
    def _node(state: PRReadinessState) -> dict[str, Any]:
        # idempotency: never redo satisfied work
        satisfied, ev = d.check(ctx)
        if satisfied:
            status, evidence = "already_satisfied", ev
        else:
            status, evidence = d.apply(ctx)
        return {
            "results": {d.id: {"status": status, "kind": d.kind,
                               "title": d.title, "evidence": evidence}},
            "audit_trail": [{"node": d.id, "phase": "plan", "status": status,
                             "evidence": evidence}],
        }
    return _node


def _gap_node(d: Deliverable, ctx: Ctx):
    def _node(state: PRReadinessState) -> dict[str, Any]:
        satisfied, ev = d.check(ctx)
        return {
            "results": {d.id: {"satisfied": satisfied, "kind": d.kind,
                               "weight": d.weight, "title": d.title,
                               "evidence": ev, "fill_hint": d.fill_hint,
                               "blocked_by": list(d.blocked_by)}},
            "audit_trail": [{"node": d.id, "phase": "gap",
                             "satisfied": satisfied, "evidence": ev}],
        }
    return _node


def _score_node(state: PRReadinessState) -> dict[str, Any]:
    results = state.get("results") or {}
    total = sum(r.get("weight", 1) for r in results.values())
    got = sum(r.get("weight", 1) for r in results.values() if r.get("satisfied"))
    gaps = sorted(
        [
            {"id": k, "title": r["title"], "kind": r["kind"], "weight": r["weight"],
             "evidence": r["evidence"], "fill_hint": r.get("fill_hint", ""),
             "blocked_by": r.get("blocked_by", [])}
            for k, r in results.items() if not r.get("satisfied")
        ],
        key=lambda g: (-g["weight"], g["id"]),
    )
    return {"fidelity": round(got / total, 3) if total else 0.0, "gaps": gaps}


# ── graph builders ─────────────────────────────────────────────────────────

def _build(mode: str, root: str | Path):
    ctx = Ctx.load(root)
    order = deliverables_in_order()
    g = StateGraph(PRReadinessState)
    factory = _plan_node if mode == "plan" else _gap_node
    prev = None
    for d in order:
        g.add_node(d.id, factory(d, ctx))
        if prev is None:
            g.set_entry_point(d.id)
        else:
            g.add_edge(prev, d.id)
        prev = d.id
    if mode == "gap":
        g.add_node("score", _score_node)
        g.add_edge(prev, "score")
        g.add_edge("score", END)
    else:
        g.add_edge(prev, END)
    return g.compile()


def build_plan_graph(root: str | Path):
    """Phase 1 — run every deliverable's idempotent apply()."""
    return _build("plan", root)


def build_gap_graph(root: str | Path):
    """Phase 2 — measure check() across deliverables; score fidelity + gaps."""
    return _build("gap", root)


# ── Phase 3 — alter the manifest to fill the gap ───────────────────────────

def propose_amendments(state: PRReadinessState) -> list[dict[str, Any]]:
    """Turn a Phase-2 gap list into concrete manifest amendments.

    This is the self-modifying step. It does NOT rewrite manifest.py (that
    edit stays human-reviewed); it returns the deltas — new deliverables to
    add or refinements to existing ones — so applying Phase 3 literally means
    pasting these into DELIVERABLES, after which re-running rebuilds a graph
    with the gap-filling nodes wired in.
    """
    amendments: list[dict[str, Any]] = []
    for gap in state.get("gaps", []):
        if gap["kind"] == "data_integration":
            amendments.append({
                "action": "add_deliverable",
                "reason": f"{gap['id']} needs an external feed; decompose into ingester work",
                "new_id": f"{gap['id']}__ingester",
                "kind": "code",
                "title": f"Ingester + projector for {gap['id']}",
                "blocked_by": [gap["id"]],
            })
        elif gap["kind"] == "legal":
            amendments.append({
                "action": "raise_blocker",
                "reason": gap["evidence"],
                "owner": "counsel",
                "gates": "all PR promotion",
            })
        elif gap["kind"] in ("edit", "localization"):
            amendments.append({
                "action": "open_pr",
                "reason": gap["fill_hint"],
                "target": gap["id"],
            })
        else:  # code / seed — Phase 1 apply() already addresses on next run
            amendments.append({
                "action": "rerun_phase1",
                "reason": f"{gap['id']} is directly buildable; plan graph closes it",
                "target": gap["id"],
            })
    return amendments


# ── convenience runner ─────────────────────────────────────────────────────

def run_gap(root: str | Path) -> PRReadinessState:
    graph = build_gap_graph(root)
    return graph.invoke({"goal": GOAL, "results": {}, "audit_trail": []})


def run_plan(root: str | Path) -> PRReadinessState:
    graph = build_plan_graph(root)
    return graph.invoke({"goal": GOAL, "results": {}, "audit_trail": []})


if __name__ == "__main__":
    import sys

    root = sys.argv[2] if len(sys.argv) > 2 else "."
    phase = sys.argv[1] if len(sys.argv) > 1 else "gap"

    if phase == "plan":
        st = run_plan(root)
        print(f"\nGOAL: {st['goal']}\n")
        print("PHASE 1 — plan graph ran these idempotent nodes:\n")
        for did, r in st["results"].items():
            print(f"  [{r['status']:>17}] {did}  ({r['kind']})")
            print(f"                      └─ {r['evidence']}")
    else:
        st = run_gap(root)
        print(f"\nGOAL: {st['goal']}\n")
        print(f"PHASE 2 — fidelity to goal: {st['fidelity']*100:.1f}%  "
              f"({len(st['gaps'])} open gaps)\n")
        print("OPEN GAPS (severity-ranked):\n")
        for g in st["gaps"]:
            print(f"  ▸ [{g['kind']:>16}] (w{g['weight']}) {g['id']}")
            print(f"        gap:  {g['evidence']}")
            print(f"        fill: {g['fill_hint']}")
            if g["blocked_by"]:
                print(f"        deps: {', '.join(g['blocked_by'])}")
        print("\nPHASE 3 — manifest amendments proposed to fill the gaps:\n")
        for a in propose_amendments(st):
            print(f"  • {a['action']}: {a.get('reason','')}")
