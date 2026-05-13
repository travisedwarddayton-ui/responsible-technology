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


# 3c ── Mirror FalkorDB :Rule nodes into Postgres credit.rule ─────────────
# Spec §3.3 mandates a credit.rule table for SQL-driven rule mutation.
# Authoritative copy stays in ontology/rules/*.yaml; this is a replica that
# unblocks SQL hot-deploy per spec §4.2.
step("3c. Mirroring FalkorDB :Rule nodes into Postgres credit.rule")
import json as _json
res = g.query("""
    MATCH (r:Rule {workspace: $ws})
    RETURN r.id AS id, r.name AS name, r.effect AS effect,
           r.tier AS tier, r.priority AS priority,
           r.condition_dsl AS dsl, r.effect_args AS args,
           r.jurisdiction_scope AS jscope,
           r.operator_scope AS oscope,
           r.segment_scope AS sscope,
           r.status AS status, r.shadow_until AS shadow_until,
           r.threshold_provenance AS prov,
           r.description AS desc,
           r.source_files AS src,
           r.version AS ver
""", {"ws": os.getenv("VM_WORKSPACE", "responsible-technology")})

with cursor() as cur:
    cur.execute("SELECT count(*) AS c FROM credit.rule")
    pre = cur.fetchone()["c"]
    for row in res.result_set:
        rid, name, effect, tier, prio, dsl, args, jscope, oscope, sscope, \
            status, shadow_until, prov, desc, src, ver = row
        # effect_args may be stored as JSON string in the graph; normalise
        if isinstance(args, str):
            try: args = _json.loads(args) if args else {}
            except Exception: args = {}
        if not isinstance(args, dict):
            args = {}
        cur.execute(
            """
            INSERT INTO credit.rule (
                rule_id, rule_name, rule_type, tier, priority,
                condition_json, action_json,
                jurisdiction_scope, operator_scope, segment_scope,
                status, shadow_until,
                threshold_provenance, description, source_file
            )
            VALUES (%s,%s,%s,%s,%s, %s::jsonb,%s::jsonb, %s,%s,%s, %s, %s, %s,%s,%s)
            ON CONFLICT (rule_id) DO UPDATE
            SET rule_name = EXCLUDED.rule_name,
                rule_type = EXCLUDED.rule_type,
                tier = EXCLUDED.tier,
                priority = EXCLUDED.priority,
                condition_json = EXCLUDED.condition_json,
                action_json = EXCLUDED.action_json,
                jurisdiction_scope = EXCLUDED.jurisdiction_scope,
                operator_scope = EXCLUDED.operator_scope,
                segment_scope = EXCLUDED.segment_scope,
                status = EXCLUDED.status,
                shadow_until = EXCLUDED.shadow_until,
                threshold_provenance = EXCLUDED.threshold_provenance,
                description = EXCLUDED.description,
                source_file = EXCLUDED.source_file,
                updated_at = now()
            """,
            (
                rid, name, effect or "unknown", int(tier or 2), int(prio or 0),
                _json.dumps({"dsl": dsl or "", "version": int(ver or 1)}),
                _json.dumps(args),
                jscope or [], oscope or [], sscope or [],
                (status or "shadow") if (status or "shadow") in ("shadow","active","retired") else "shadow",
                shadow_until if shadow_until else None,
                prov, desc,
                (src[0] if isinstance(src, list) and src else None),
            ),
        )
    cur.execute("SELECT count(*) AS c FROM credit.rule")
    post = cur.fetchone()["c"]
ok(f"credit.rule: {pre} → {post} rows")


# 3d ── Seed compliance.processing_basis catalog (Spec §6.1) ──────────────
step("3d. Seeding compliance.processing_basis from ontology/compliance/")
import pathlib as _pl
from vm.compliance import load_catalog_from_yaml
_yaml = _pl.Path("/app/ontology/compliance/processing_basis.yaml")
if not _yaml.exists():
    _yaml = _pl.Path(__file__).resolve().parent.parent / "ontology" / "compliance" / "processing_basis.yaml"
n_basis = load_catalog_from_yaml(_yaml)
ok(f"compliance.processing_basis: {n_basis} entries")


# 3e ── Register active vault key (Spec §6.6) ─────────────────────────────
step("3e. Registering active vault key in vault.key_registry")
try:
    from vm.compliance import register_active_key
    info = register_active_key()
    ok(f"vault key v{info['key_version']} registered (fingerprint {info['fingerprint'][:12]}…)")
except Exception as e:
    print(f"   ! vault key registration skipped: {e}")


# 3f ── Seed 11 :Concept nodes + 16 typed edges (ADR-013 + ontology-driven §3) ─
step("3f. Seeding 11 :Concept nodes from ontology/concepts/*.yaml")
from scripts import seed_concepts
concept_counts = seed_concepts.run(
    graph=g,
    workspace=os.getenv("VM_WORKSPACE", "responsible-technology"),
)
ok(f":Concept: {concept_counts['concepts']} nodes, "
   f"{concept_counts['edges']} typed edges")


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
