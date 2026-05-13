"""Seed the 11 :Concept nodes into FalkorDB from ontology/concepts/*.yaml.

Per ADR-013 (YAML as source of truth) + ADR-014 (ontology in FalkorDB) +
docs/ontology-driven-architecture.md §3 (the 11-concept canonical
ontology). Idempotent: every run MERGEs by (name, workspace) so re-runs
on an already-seeded graph are no-ops.

The seeder is intentionally separate from `scripts.seed_ontology` so the
concept layer (META-schema; what the agent reads to know what a 'Rule'
or 'Person' is) stays distinct from the instance layer (the 1534 :Rule
nodes, 41 :ReasonCode, 886 :Reference, etc.) that seed_ontology
populates.

Embedding: uses the existing Jina v2 embedder via VM_EMBED_BASE_URL
(consistent with all other ontology rows). The voyage_embedding
dual-embedding column from ontology-driven-architecture §3.0 is a
follow-up — flagged TODO below.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import time

import yaml

log = logging.getLogger("vm.seed_concepts")

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONCEPTS_DIR = ROOT / "ontology" / "concepts"

# Expected canonical set — failing closed if a file is missing makes a
# silent ontology drift impossible.
EXPECTED_CONCEPTS = {
    "Person", "CreditFacility", "LimitEvent", "Drawdown", "Rule",
    "Feature", "Operator", "Binding", "RiskSignal", "ComplianceCase",
    "Jurisdiction",
}

# Reuse the embed helper from seed_ontology so the model + base URL
# are configured in exactly one place.
from scripts.seed_ontology import _embed  # noqa: E402


VALID_SCOPES = {"person", "platform"}


def _load_concept_yaml(path: pathlib.Path) -> dict:
    doc = yaml.safe_load(path.read_text()) or {}
    if not doc.get("name"):
        raise ValueError(f"{path}: missing top-level `name`")
    if not doc.get("description"):
        raise ValueError(f"{path}: missing top-level `description`")
    # ADR-017: every concept must declare its scope (person | platform).
    # Failing closed on missing scope prevents a new concept silently
    # defaulting to either substrate-layout assumption.
    scope = doc.get("scope")
    if scope not in VALID_SCOPES:
        raise ValueError(
            f"{path}: scope must be one of {sorted(VALID_SCOPES)} "
            f"per ADR-017; got {scope!r}"
        )
    doc.setdefault("mappings", {})
    doc.setdefault("edges", [])
    return doc


def run(*, graph, workspace: str) -> dict[str, int]:
    """Apply ontology/concepts/*.yaml into FalkorDB. Returns counts."""
    counts = {"concepts": 0, "edges": 0}

    def q(cypher: str, params: dict | None = None):
        return graph.query(cypher, params or {})

    ts = int(time.time() * 1000)
    W = {"ws": workspace}

    # ── 1. Load all concept YAMLs + validate the set is complete ───────
    if not CONCEPTS_DIR.exists():
        raise FileNotFoundError(
            f"{CONCEPTS_DIR} does not exist — concept seeding requires "
            "the YAML files from ontology/concepts/."
        )

    docs: dict[str, dict] = {}
    for path in sorted(CONCEPTS_DIR.glob("*.yaml")):
        doc = _load_concept_yaml(path)
        docs[doc["name"]] = doc

    missing = EXPECTED_CONCEPTS - docs.keys()
    extra = docs.keys() - EXPECTED_CONCEPTS
    if missing:
        raise ValueError(
            f"missing canonical concept YAMLs: {sorted(missing)} "
            "(see docs/ontology-driven-architecture.md §3.1)"
        )
    if extra:
        log.warning("non-canonical concept YAMLs present: %s", sorted(extra))

    # ── 2. MERGE each :Concept node with embedding + mappings JSON ─────
    for name, doc in docs.items():
        text = f"Concept {name}: {doc['description']}"
        emb = _embed(text)
        params = {
            **W,
            "name": name,
            "description": doc["description"].strip(),
            "scope": doc["scope"],
            "mappings": json.dumps(doc.get("mappings") or {}),
            "ts": ts,
        }
        # FalkorDB Cypher: vecf32() only takes literal-shaped arrays via
        # parameter; the seed_ontology pattern handles this by conditionally
        # appending the SET clause.
        emb_set = ", c.embedding = vecf32($emb)" if emb else ""
        if emb:
            params["emb"] = emb
        q(
            """
            MATCH (w:Workspace {id: $ws})
            MERGE (c:Concept {name: $name, workspace: $ws})
            SET c.description = $description,
                c.scope = $scope,
                c.mappings = $mappings,
                c.updated_at = $ts
            """ + emb_set + """
            MERGE (w)-[:CONTAINS]->(c)
            """,
            params,
        )
        counts["concepts"] += 1

    # ── 3. MERGE the typed edges declared on each concept ──────────────
    for name, doc in docs.items():
        for edge in doc.get("edges") or []:
            rel = edge.get("rel")
            target = edge.get("to")
            if not rel or not target:
                raise ValueError(
                    f"{name}.yaml has malformed edge entry {edge!r}; "
                    "expected `rel:` and `to:` keys."
                )
            if target not in EXPECTED_CONCEPTS:
                raise ValueError(
                    f"{name}.yaml declares edge to unknown concept {target!r}; "
                    f"expected one of {sorted(EXPECTED_CONCEPTS)}"
                )
            # Cypher cannot parameterise relationship-type identifiers, so
            # we interpolate after validating that `rel` is uppercase
            # snake. This is safe because `rel` comes from our own YAML
            # repo, not user input.
            if not rel.replace("_", "").isalnum() or rel != rel.upper():
                raise ValueError(
                    f"{name}.yaml: edge type {rel!r} must be UPPER_SNAKE alphanumeric"
                )
            q(
                f"""
                MATCH (src:Concept {{name: $src, workspace: $ws}})
                MATCH (dst:Concept {{name: $dst, workspace: $ws}})
                MERGE (src)-[r:{rel}]->(dst)
                ON CREATE SET r.created_at = $ts
                """,
                {**W, "src": name, "dst": target, "ts": ts},
            )
            counts["edges"] += 1

    print(f"   {counts}")
    return counts


if __name__ == "__main__":
    from falkordb import FalkorDB
    g = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "localhost"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    ).select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))
    print(run(
        graph=g,
        workspace=os.getenv("VM_WORKSPACE", "responsible-technology"),
    ))
