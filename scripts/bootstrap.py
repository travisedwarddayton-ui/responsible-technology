"""Bootstrap the stack:
  1. Apply Postgres DDL
  2. Apply FalkorDB DDL (vector indexes + range indexes + UNIQUE constraints)
  3. Seed rules + reason codes + references + spec requirements
  4. Seed demo personas (so the chat UI has something to talk about)

Run via `docker compose up init`. Idempotent.
"""

from __future__ import annotations

import os
import sys
import time
import importlib

GREEN = "\033[32m"; YEL = "\033[33m"; END = "\033[0m"

def step(label: str):
    print(f"\n{YEL}━━ {label} ━━{END}", flush=True)

def ok(msg: str):
    print(f"{GREEN}✓{END} {msg}", flush=True)


# 1 ── Postgres DDL ────────────────────────────────────────────────────────
step("1. Applying Postgres schema")
from vm.db.postgres import apply_schema
v = apply_schema()
ok(f"schema_version = {v}")


# 2 ── FalkorDB DDL ────────────────────────────────────────────────────────
step("2. Applying FalkorDB DDL (indexes + constraints)")

# The DDL applicator imports `server` from /opt/mem-mcp which only exists in
# the workbench container. Inline a stripped-down version that hits FalkorDB
# directly via the public client.
from falkordb import FalkorDB
host = os.getenv("VM_FALKOR_HOST", "falkordb")
port = int(os.getenv("VM_FALKOR_PORT", "6379"))
graph_name = os.getenv("VM_FALKOR_GRAPH", "vm")
db = FalkorDB(host=host, port=port)
g = db.select_graph(graph_name)

VECTOR_INDEXES = [
    ("Rule", "embedding"), ("ReasonCode", "embedding"),
    ("Reference", "embedding"), ("Jurisdiction", "embedding"),
    ("SpecRequirement", "embedding"),
]
RANGE_INDEXES = [
    ("Rule", "id"), ("Rule", "workspace"), ("Rule", "name"),
    ("Rule", "status"), ("Rule", "tier"),
    ("ReasonCode", "code"), ("ReasonCode", "workspace"),
    ("Reference", "id"), ("Reference", "source"), ("Reference", "workspace"),
    ("Jurisdiction", "code"), ("Jurisdiction", "workspace"),
    ("ConceptRef", "path"), ("ConceptRef", "workspace"),
    ("SpecRequirement", "id"), ("SpecRequirement", "kind"),
    ("SpecRequirement", "workspace"),
]
UNIQUE_CONSTRAINTS = [
    ("Rule", "id"), ("ReasonCode", "code"), ("Reference", "id"),
    ("Jurisdiction", "code"), ("SpecRequirement", "id"),
]

def _safe(label: str, fn):
    try:
        fn()
        ok(label)
    except Exception as e:
        msg = str(e).lower()
        if "already" in msg or "exist" in msg or "duplicate" in msg:
            ok(f"{label} (already present)")
        else:
            print(f"   ! {label} → {e}")

for label, prop in VECTOR_INDEXES:
    _safe(f"vector :{label}({prop})", lambda l=label, p=prop: g.query(
        f"CREATE VECTOR INDEX FOR (n:{l}) ON (n.{p}) "
        f"OPTIONS {{dimension: 768, similarityFunction: 'cosine'}}"))
for label, prop in RANGE_INDEXES:
    _safe(f"range :{label}({prop})", lambda l=label, p=prop: g.query(
        f"CREATE INDEX FOR (n:{l}) ON (n.{p})"))
for label, prop in UNIQUE_CONSTRAINTS:
    _safe(f"UNIQUE :{label}({prop})", lambda l=label, p=prop: db.connection.execute_command(
        "GRAPH.CONSTRAINT", "CREATE", graph_name,
        "UNIQUE", "NODE", l, "PROPERTIES", "1", p))


# 3 ── Seed ontology (rules + codes + refs + spec requirements) ───────────
step("3. Seeding ontology into FalkorDB")
from scripts import seed_ontology
seed_ontology.run(graph=g, workspace=os.getenv("VM_WORKSPACE", "responsible-technology"))


# 3b ── Mirror jurisdictions into Postgres ref.jurisdictions ──────────────
step("3b. Seeding Postgres ref.jurisdictions from JURISDICTIONS_REGISTRY")
from vm.db import cursor
with cursor() as cur:
    cur.execute("SELECT count(*) AS c FROM ref.jurisdictions")
    pre = cur.fetchone()["c"]
    for code, (name, regulator) in seed_ontology.JURISDICTIONS_REGISTRY.items():
        cur.execute(
            """
            INSERT INTO ref.jurisdictions (code, name, regulator, banned)
            VALUES (%s, %s, %s, FALSE)
            ON CONFLICT (code) DO UPDATE
            SET name = EXCLUDED.name,
                regulator = EXCLUDED.regulator
            """,
            (code, name, regulator),
        )
    cur.execute("SELECT count(*) AS c FROM ref.jurisdictions")
    post = cur.fetchone()["c"]
ok(f"ref.jurisdictions: {pre} → {post} rows")


# 4 ── Seed demo personas ─────────────────────────────────────────────────
step("4. Seeding demo personas + facilities + bindings + history")
from scripts import seed_demo
persona_ids = seed_demo.run()


# 5 ── Warm features for personas (so simulate_authorise actually fires) ──
step("5. Warming features for personas")
from vm.features.projector import warm_all
from vm.features.cache import FeatureCache
fc = FeatureCache()
for name, pid in persona_ids.items():
    n = warm_all(pid, cache=fc)
    ok(f"{name}: {n} features warmed")

print(f"\n{GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━{END}")
print(f"{GREEN}Bootstrap complete. Decision Service starting on :8000{END}")
print(f"{GREEN}Open http://localhost:8000/ in a browser.{END}")
print(f"{GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━{END}\n")
