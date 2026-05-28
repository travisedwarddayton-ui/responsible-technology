"""HTTP router for LangGraph topology + run-history inspection.

Endpoints:
  GET  /v1/graphs                       — list compiled graphs in the service
  GET  /v1/graphs/{name}/topology       — Mermaid source + node/edge lists
  GET  /v1/graphs/runs                  — recent run summaries (credit.limit_event)
  GET  /v1/graphs/runs/{run_id}/trace   — ordered audit trail for a run

Observation-only: no graph is *invoked* from this router. The traces are
assembled from data the graphs already persist — `credit.limit_event`
(the canonical decision artifact) joined with `audit.event_log` via
`payload->>'artifact_id' = compiled_artifact_id`.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel

from vm.agent.graph import build_agent
from vm.db import cursor
from vm.decisions.decide import get_decide_graph
from vm.governor.graph import get_governor_graph

log = logging.getLogger("vm.service.graphs")
router = APIRouter(prefix="/v1/graphs", tags=["graphs"])


_REGISTRY: dict[str, tuple[Any, str]] = {
    "decide": (
        get_decide_graph,
        "LIVE-mode decision graph (ADR-015): facility load → artifact stamp → "
        "tier-1/tier-2 evaluate → derive_response → commit (skipped on simulate) "
        "→ differential check.",
    ),
    "governor": (
        get_governor_graph,
        "Regulatory-governor graph (ADR-018): one linear core that every "
        "trigger flows through — person/facility/rules/features/compliance "
        "load → tier sweep → outcome → effects → audit row → commit/propagate.",
    ),
    "agent": (
        lambda: build_agent(with_checkpointer=False),
        "Limit-tuning agent: gather_context → parallel evaluators "
        "(graph_recall / feature_snapshot / policy_check) → synthesise → "
        "router → human_signoff | autonomous_commit → post_commit. Persisted "
        "via Postgres checkpointer in production.",
    ),
}


def _autoregister_vm_workflows() -> None:
    """Discover every `vm.workflows.<pkg>.graph:get_<x>_graph` factory.

    Idempotent on names already in the registry (so the curated entries
    above keep their descriptions). Anything new lands with the package
    name as the key and no description.
    """
    import importlib
    import pkgutil

    try:
        wf_pkg = importlib.import_module("vm.workflows")
    except ImportError:
        return
    for mod_info in pkgutil.iter_modules(wf_pkg.__path__):
        if not mod_info.ispkg:
            continue
        name = mod_info.name
        if name in _REGISTRY:
            continue
        try:
            graph_mod = importlib.import_module(f"vm.workflows.{name}.graph")
        except ImportError:
            continue
        factory = None
        for attr in dir(graph_mod):
            if attr.startswith("get_") and attr.endswith("_graph"):
                fn = getattr(graph_mod, attr)
                if callable(fn):
                    factory = fn
                    break
        if factory is None:
            continue
        desc = (graph_mod.__doc__ or "").strip().split("\n", 1)[0]
        _REGISTRY[name] = (factory, desc or f"vm.workflows.{name} graph")


_autoregister_vm_workflows()

_TOPOLOGY_CACHE: dict[str, "GraphTopology"] = {}


class GraphSummary(BaseModel):
    name: str
    description: str
    node_count: int
    edge_count: int


class GraphEdge(BaseModel):
    source: str
    target: str
    conditional: bool = False


class GraphTopology(BaseModel):
    name: str
    description: str
    mermaid: str
    nodes: list[str]
    edges: list[GraphEdge]


class RunSummary(BaseModel):
    run_id: str
    graph: str
    facility_id: str
    change_type: str
    delta: str
    rule_id: str | None = None
    reason_code: str
    compiled_artifact_id: str | None = None
    effective_at: str


class TraceEvent(BaseModel):
    sequence_no: int
    actor_type: str
    actor_id: str
    action: str
    resource_type: str
    resource_id: str | None = None
    payload: dict | None = None
    occurred_at: str


class RunTrace(BaseModel):
    run: RunSummary
    events: list[TraceEvent]
    node_actions: dict[str, list[str]]


def _build_topology(name: str) -> GraphTopology:
    if name in _TOPOLOGY_CACHE:
        return _TOPOLOGY_CACHE[name]
    factory, desc = _REGISTRY[name]
    raw = factory().get_graph()
    nodes = [n for n in raw.nodes if not n.startswith("__")]
    edges: list[GraphEdge] = []
    for e in raw.edges:
        src = getattr(e, "source", None)
        tgt = getattr(e, "target", None)
        if not src or not tgt:
            continue
        edges.append(GraphEdge(
            source=src,
            target=tgt,
            conditional=bool(getattr(e, "conditional", False)),
        ))
    topo = GraphTopology(
        name=name,
        description=desc,
        mermaid=raw.draw_mermaid(),
        nodes=nodes,
        edges=edges,
    )
    _TOPOLOGY_CACHE[name] = topo
    return topo


def _row_to_run(row: dict) -> RunSummary:
    return RunSummary(
        run_id=str(row["event_id"]),
        # Today every limit_event row is produced by the governor pipeline
        # (commit_effects). Once decide.commit_decision starts stamping its
        # own marker we can branch here.
        graph="governor",
        facility_id=str(row["facility_id"]),
        change_type=str(row["change_type"]),
        delta=str(row["delta"]),
        rule_id=row.get("rule_id"),
        reason_code=row["reason_code"],
        compiled_artifact_id=row.get("compiled_artifact_id"),
        effective_at=row["effective_at"].isoformat(),
    )


@router.get("", response_model=list[GraphSummary])
def list_graphs():
    out: list[GraphSummary] = []
    for name in _REGISTRY:
        t = _build_topology(name)
        out.append(GraphSummary(
            name=name,
            description=t.description,
            node_count=len(t.nodes),
            edge_count=len(t.edges),
        ))
    return out


@router.get("/{name}/topology", response_model=GraphTopology)
def get_topology(name: str = Path(...)):
    if name not in _REGISTRY:
        raise HTTPException(status_code=404, detail=f"unknown graph: {name}")
    return _build_topology(name)


@router.get("/runs", response_model=list[RunSummary])
def list_runs(limit: int = 50):
    limit = max(1, min(limit, 200))
    with cursor() as cur:
        cur.execute(
            """
            SELECT event_id, facility_id, change_type::text AS change_type,
                   delta::text AS delta, rule_id, reason_code,
                   compiled_artifact_id, effective_at
            FROM credit.limit_event
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        return [_row_to_run(r) for r in cur.fetchall()]


@router.get("/runs/{run_id}/trace", response_model=RunTrace)
def get_trace(run_id: str = Path(...)):
    with cursor() as cur:
        cur.execute(
            """
            SELECT event_id, facility_id, change_type::text AS change_type,
                   delta::text AS delta, rule_id, reason_code,
                   compiled_artifact_id, effective_at
            FROM credit.limit_event
            WHERE event_id = %s
            """,
            (run_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="run not found")
        run = _row_to_run(row)

        artifact_id = row.get("compiled_artifact_id")
        if artifact_id:
            cur.execute(
                """
                SELECT sequence_no, actor_type::text AS actor_type, actor_id,
                       action, resource_type, resource_id, payload, occurred_at
                FROM audit.event_log
                WHERE payload->>'artifact_id' = %s
                   OR resource_id = %s
                ORDER BY sequence_no
                """,
                (artifact_id, row["event_id"]),
            )
        else:
            cur.execute(
                """
                SELECT sequence_no, actor_type::text AS actor_type, actor_id,
                       action, resource_type, resource_id, payload, occurred_at
                FROM audit.event_log
                WHERE resource_id = %s
                ORDER BY sequence_no
                """,
                (row["facility_id"],),
            )
        events = [
            TraceEvent(
                sequence_no=e["sequence_no"],
                actor_type=e["actor_type"],
                actor_id=e["actor_id"],
                action=e["action"],
                resource_type=e["resource_type"],
                resource_id=str(e["resource_id"]) if e["resource_id"] else None,
                payload=e["payload"],
                occurred_at=e["occurred_at"].isoformat(),
            )
            for e in cur.fetchall()
        ]

    # Heuristic mapping: each governor node calls audit.append_event with an
    # action prefix we can recover. emit_audit_trail writes
    # CREDIT_LIMIT_<EFFECT> from inside `emit_audit_trail`, and most U-codes
    # land in the same node-of-origin. The map below is best-effort and
    # surfaces a "which graph nodes fired" hint in the UI; if the action
    # doesn't match any node, the event still appears in the linear trace.
    node_actions: dict[str, list[str]] = {}
    topo = _build_topology(run.graph)
    for ev in events:
        match = _guess_node(ev.action, topo.nodes)
        if match:
            node_actions.setdefault(match, []).append(ev.action)

    return RunTrace(run=run, events=events, node_actions=node_actions)


def _guess_node(action: str, nodes: list[str]) -> str | None:
    a = action.lower()
    # Specific high-signal cases first.
    if a.startswith("credit_limit_"):
        return "emit_audit_trail" if "emit_audit_trail" in nodes else None
    if "tier1" in a or "tier_1" in a:
        return "regulate_tier1" if "regulate_tier1" in nodes else None
    if "tier2" in a or "tier_2" in a or "two_tier" in a:
        return "regulate_tier2" if "regulate_tier2" in nodes else None
    if "commit" in a:
        return "commit_effects" if "commit_effects" in nodes else None
    if "limit_event_ok" in a or "mint_ok" in a:
        return "commit_effects" if "commit_effects" in nodes else None
    # Fallback: literal substring match against node names.
    for n in nodes:
        if n.lower() in a:
            return n
    return None
