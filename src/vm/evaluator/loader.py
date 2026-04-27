"""Load active rules from FalkorDB and compile to in-memory ASTs.

Read source-of-truth from FalkorDB (no YAML parsing at hot-path time).
The compiled set is held in DragonflyDB for cross-process sharing AND
in-process for single-process latency.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Iterable

import redis
from falkordb import FalkorDB

from vm.rules.dsl import compile_expr, AST, DSLError

FALKOR_HOST = os.getenv("VM_FALKOR_HOST", "localhost")
FALKOR_PORT = int(os.getenv("VM_FALKOR_PORT", "6379"))
FALKOR_GRAPH = os.getenv("VM_FALKOR_GRAPH", "workbench_memory")
WORKSPACE = os.getenv("VM_WORKSPACE", "responsible-technology")


@dataclass(frozen=True)
class CompiledRule:
    id: str
    name: str
    tier: int
    effect: str
    priority: int
    status: str
    version: int
    threshold_provenance: str
    description: str
    condition_dsl: str
    condition_ast: AST
    effect_args: dict
    reads: tuple[str, ...]
    carries: tuple[str, ...]
    cites: tuple[str, ...]
    governed_by: tuple[str, ...]


def _falkor_graph():
    db = FalkorDB(host=FALKOR_HOST, port=FALKOR_PORT)
    return db.select_graph(FALKOR_GRAPH)


def _q(g, cypher: str, params: dict | None = None):
    res = g.query(cypher, params or {})
    cols = res.header
    return [
        {col[1] if isinstance(col, (list, tuple)) else col: row[i] for i, col in enumerate(cols)}
        for row in res.result_set
    ]


def load_rules(*, statuses: Iterable[str] = ("active", "shadow")) -> list[CompiledRule]:
    """Pull all rules in the given statuses from FalkorDB and compile."""
    g = _falkor_graph()
    statuses = list(statuses)
    rule_rows = _q(g, """
        MATCH (r:Rule)
        WHERE r.workspace = $ws AND r.status IN $statuses
        RETURN r.id AS id, r.name AS name, r.tier AS tier, r.effect AS effect,
               r.priority AS priority, r.status AS status, r.version AS version,
               r.threshold_provenance AS provenance,
               r.description AS description, r.condition_dsl AS condition_dsl,
               r.effect_args AS effect_args
        ORDER BY r.priority DESC, r.id ASC
    """, {"ws": WORKSPACE, "statuses": statuses})

    compiled: list[CompiledRule] = []
    for r in rule_rows:
        # edges
        edge = lambda rel: tuple(sorted(
            row["t"] for row in _q(g,
                f"MATCH (rule:Rule {{id: $id, workspace: $ws}})-[:{rel}]->(x) "
                f"RETURN coalesce(x.code, x.path, x.name, x.source) AS t",
                {"id": r["id"], "ws": WORKSPACE},
            ) if row.get("t") is not None
        ))
        try:
            ast = compile_expr(r["condition_dsl"].strip())
        except DSLError as e:
            raise DSLError(f"rule {r['id']} ({r['name']}): {e}") from e

        try:
            effect_args = json.loads(r["effect_args"]) if r["effect_args"] else {}
        except Exception:
            effect_args = {}

        compiled.append(CompiledRule(
            id=r["id"], name=r["name"], tier=int(r["tier"]),
            effect=r["effect"], priority=int(r["priority"]),
            status=r["status"], version=int(r["version"] or 1),
            threshold_provenance=r["provenance"],
            description=r["description"] or "",
            condition_dsl=r["condition_dsl"],
            condition_ast=ast,
            effect_args=effect_args,
            reads=edge("READS"),
            carries=edge("CARRIES"),
            cites=edge("CITES"),
            governed_by=edge("GOVERNED_BY"),
        ))
    return compiled


# ── Cross-process cache (DragonflyDB) ────────────────────────────────────

class CompiledRuleCache:
    """Tier 2 reads compiled rule metadata from this cache; ASTs are
    re-compiled from condition_dsl on cache miss to avoid pickling."""

    def __init__(self, url: str | None = None):
        self._r = redis.Redis.from_url(
            url or os.getenv("VM_DRAGONFLY_URL", "redis://localhost:6379/0"),
            decode_responses=True,
        )

    def warm(self, rules: list[CompiledRule]) -> int:
        pipe = self._r.pipeline()
        active_ids: list[str] = []
        for r in rules:
            payload = {
                "id": r.id, "name": r.name, "tier": r.tier,
                "effect": r.effect, "priority": r.priority,
                "status": r.status, "version": r.version,
                "condition_dsl": r.condition_dsl,
                "effect_args": r.effect_args,
                "reads": list(r.reads), "carries": list(r.carries),
                "cites": list(r.cites), "governed_by": list(r.governed_by),
                "threshold_provenance": r.threshold_provenance,
                "description": r.description,
            }
            pipe.set(f"rule:{r.id}", json.dumps(payload))
            if r.status == "active":
                active_ids.append(r.id)
        pipe.delete("rule_index:active")
        if active_ids:
            pipe.sadd("rule_index:active", *active_ids)
        pipe.execute()
        return len(rules)

    def active_ids(self) -> set[str]:
        return self._r.smembers("rule_index:active") or set()
