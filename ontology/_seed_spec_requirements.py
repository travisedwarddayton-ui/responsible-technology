"""
Seed spec requirements from
  /work/ontology/spec-requirements/_v1_spec_requirements.yaml
into FalkorDB workspace=responsible-technology.

Creates one :SpecRequirement node per entry across:
  - 8  domains          (kind=domain)
  - 25 tables           (kind=table)        with REALIZES → :Concept where mapped
                                            and BELONGS_TO → domain
  - 6  RT principles    (kind=principle)
  - 5  API endpoints    (kind=api_endpoint)
  - 18 Kafka topics     (kind=event_topic)
  - 6  build stages     (kind=build_stage)  with DEPENDS_ON
  - 6  spec decisions   (kind=open_decision)

Total: ~74 nodes. Idempotent on (id, workspace).
Vector index registered on :SpecRequirement(embedding) so agents can
recall("show me the immutable audit log requirement") and find the right
node.
"""

import sys, json
sys.path.insert(0, "/opt/mem-mcp")
import server, yaml

WS = "responsible-technology"
W  = {"ws": WS}
ts = server._now_ms()
SRC_FILE = "ontology/spec-requirements/_v1_spec_requirements.yaml"

def emb(text: str) -> list[float]:
    return server._embed(text)

def run(cypher: str, params: dict | None = None):
    return server._q(cypher, {**(params or {}), **W})

with open(f"/work/{SRC_FILE}") as f:
    doc = yaml.safe_load(f)


# ─── Vector index (idempotent) ──────────────────────────────────────────
print("[0] Ensuring :SpecRequirement vector index…")
try:
    run(
        "CREATE VECTOR INDEX FOR (n:SpecRequirement) ON (n.embedding) "
        "OPTIONS {dimension: 768, similarityFunction: 'cosine'}"
    )
    print("    → created")
except Exception as e:
    if "already" in str(e).lower() or "exist" in str(e).lower():
        print("    → already present")
    else:
        raise


def upsert(req_id: str, kind: str, name: str, embed_text: str, props: dict):
    """MERGE a :SpecRequirement and CONTAINS edge from workspace."""
    e = emb(embed_text)
    cypher = """
        MERGE (w:Workspace {id: $ws})
        MERGE (r:SpecRequirement {id: $id, workspace: $ws})
        SET r.kind         = $kind,
            r.name         = $name,
            r.spec_section = $spec_section,
            r.summary      = $summary,
            r.props_json   = $props_json,
            r.source_files = $source_files,
            r.created_at   = $ts,
            r.embedding    = vecf32($emb)
        MERGE (w)-[:CONTAINS]->(r)
    """
    run(cypher, {
        "id":           req_id,
        "kind":         kind,
        "name":         name,
        "spec_section": props.get("spec_section", ""),
        "summary":      props.get("summary", "")[:1000],
        "props_json":   json.dumps(props, default=str),
        "source_files": [SRC_FILE],
        "ts":           ts,
        "emb":          e,
    })


# ─── Domains (D1-D8) ────────────────────────────────────────────────────
print("\n[1] Domains")
for d in doc["domains"]:
    text = f"Spec domain {d['id']} — {d['name']} ({d['type']}). {d['owns']}"
    upsert(d["id"], "domain", d["name"], text, {
        "spec_section": d["spec_section"],
        "type":         d["type"],
        "owns":         d["owns"],
        "summary":      d["owns"],
    })
print(f"    → {len(doc['domains'])} domains")


# ─── Tables (with REALIZES → :Concept and BELONGS_TO → domain) ──────────
print("\n[2] Tables (with edges to concepts + domains)")
n_realises = 0
n_belongs  = 0
for t in doc["tables"]:
    fields_text = " | ".join(str(f) for f in (t.get("fields_key") or []))
    text = (f"Spec table {t['table_name']} in {t['domain_id']}. "
            f"{t['summary']} Fields: {fields_text}")
    upsert(t["id"], "table", t["table_name"], text, {
        "spec_section":     t["spec_section"],
        "table_name":       t["table_name"],
        "domain_id":        t["domain_id"],
        "realises_concept": t.get("realises_concept"),
        "fields_key":       [str(f) for f in (t.get("fields_key") or [])],
        "summary":          t["summary"],
        "superseded_by":    t.get("superseded_by"),
    })
    # BELONGS_TO domain
    run("""
        MATCH (t:SpecRequirement {id: $tid, workspace: $ws})
        MATCH (d:SpecRequirement {id: $did, workspace: $ws})
        MERGE (t)-[:BELONGS_TO]->(d)
    """, {"tid": t["id"], "did": t["domain_id"]})
    n_belongs += 1
    # REALIZES :Concept (when mapped)
    if t.get("realises_concept"):
        rows = run("""
            MATCH (t:SpecRequirement {id: $tid, workspace: $ws})
            MATCH (c:Concept {name: $cname, workspace: $ws})
            MERGE (t)-[:REALIZES]->(c)
            RETURN c.name AS n
        """, {"tid": t["id"], "cname": t["realises_concept"]})
        if rows:
            n_realises += 1
print(f"    → {len(doc['tables'])} tables, {n_belongs} BELONGS_TO, "
      f"{n_realises} REALIZES")


# ─── Principles ────────────────────────────────────────────────────────
print("\n[3] RT Principles")
for p in doc["principles"]:
    text = f"RT principle {p['id']} — {p['name']}. {p['description']}"
    upsert(p["id"], "principle", p["name"], text, {
        "spec_section": p["spec_section"],
        "summary":      p["description"],
    })
print(f"    → {len(doc['principles'])} principles")


# ─── API endpoints ──────────────────────────────────────────────────────
print("\n[4] API endpoints")
for a in doc["api_endpoints"]:
    text = f"Operator API {a['method']} {a['path']} — {a['purpose']}"
    upsert(a["id"], "api_endpoint", f"{a['method']} {a['path']}", text, {
        "spec_section": a["spec_section"],
        "method":       a["method"],
        "path":         a["path"],
        "summary":      a["purpose"],
    })
print(f"    → {len(doc['api_endpoints'])} endpoints")


# ─── Event topics ───────────────────────────────────────────────────────
print("\n[5] Kafka event topics")
for e in doc["event_topics"]:
    text = f"Kafka topic {e['topic']} — emitted when {e['emitted_when']}"
    upsert(e["id"], "event_topic", e["topic"], text, {
        "spec_section": e["spec_section"],
        "topic":        e["topic"],
        "emitted_when": e["emitted_when"],
        "summary":      e["emitted_when"],
    })
print(f"    → {len(doc['event_topics'])} topics")


# ─── Build stages (with DEPENDS_ON) ─────────────────────────────────────
print("\n[6] Build stages")
for s in doc["build_stages"]:
    text = f"Build stage {s['stage_no']} — {s['name']}. {s['description']}"
    upsert(s["id"], "build_stage", s["name"], text, {
        "spec_section": s["spec_section"],
        "stage_no":     s["stage_no"],
        "depends_on":   s.get("depends_on", []),
        "summary":      s["description"],
    })
n_deps = 0
for s in doc["build_stages"]:
    for dep in s.get("depends_on", []):
        run("""
            MATCH (a:SpecRequirement {id: $a, workspace: $ws})
            MATCH (b:SpecRequirement {id: $b, workspace: $ws})
            MERGE (a)-[:DEPENDS_ON]->(b)
        """, {"a": s["id"], "b": dep})
        n_deps += 1
print(f"    → {len(doc['build_stages'])} stages, {n_deps} DEPENDS_ON edges")


# ─── Open spec-level decisions ──────────────────────────────────────────
print("\n[7] Open spec decisions")
for q in doc["open_decisions"]:
    text = f"Open spec decision {q['id']}: {q['question']} (recommendation: {q['spec_recommendation']})"
    upsert(q["id"], "open_decision", q["question"][:80], text, {
        "spec_section":        q["spec_section"],
        "question":            q["question"],
        "spec_recommendation": q["spec_recommendation"],
        "status":              q.get("status", "open"),
        "summary":             q["question"],
    })
print(f"    → {len(doc['open_decisions'])} decisions")


# ─── Verification ──────────────────────────────────────────────────────
print("\n[8] Verification")
print("\n  By kind:")
for r in run(
    "MATCH (s:SpecRequirement) WHERE s.workspace=$ws "
    "RETURN s.kind AS kind, count(*) AS n ORDER BY n DESC"
):
    print(f"    {r['kind']:<16s} {r['n']}")

print("\n  Edge inventory:")
for r in run(
    "MATCH (s:SpecRequirement)-[e]->(x) WHERE s.workspace=$ws "
    "RETURN type(e) AS rel, labels(x) AS target, count(*) AS n ORDER BY n DESC"
):
    print(f"    {r['rel']:<14s} → {r['target']}  {r['n']}")

print("\n  Concepts realised by spec tables:")
for r in run("""
    MATCH (t:SpecRequirement {kind:'table'})-[:REALIZES]->(c:Concept)
    WHERE t.workspace=$ws
    RETURN c.name AS concept, count(t) AS realising_tables, collect(t.name) AS tables
    ORDER BY realising_tables DESC
"""):
    print(f"    :Concept {r['concept']:<18s} ← {r['realising_tables']} table(s): {r['tables']}")

print("\n  Domains and their tables:")
for r in run("""
    MATCH (t:SpecRequirement {kind:'table'})-[:BELONGS_TO]->(d:SpecRequirement {kind:'domain'})
    WHERE t.workspace=$ws
    RETURN d.id AS dom_id, d.name AS domain, count(t) AS tables, collect(t.name) AS table_names
    ORDER BY dom_id
"""):
    print(f"    {r['dom_id']} {r['domain']:<24s} {r['tables']} tables: {r['table_names']}")

print("\n  Tables with NO :Concept mapping (the ontology gap):")
gap_rows = run("""
    MATCH (t:SpecRequirement {kind:'table'})-[:BELONGS_TO]->(d)
    WHERE t.workspace=$ws AND NOT EXISTS { MATCH (t)-[:REALIZES]->() }
    RETURN d.id AS dom, t.name AS table_name
    ORDER BY dom, table_name
""")
for r in gap_rows:
    print(f"    {r['dom']}  {r['table_name']}")
print(f"\n  → {len(gap_rows)} unmapped spec tables")

print("\n[9] Sample semantic recall against :SpecRequirement")
for q in [
    "where do we track self exclusions",
    "double entry accounting requirement",
    "how do we prove a decision is reproducible",
    "when does a binding get revoked",
    "what audit trail does the spec require",
]:
    qv = emb(q)
    print(f"\n  Q: {q!r}")
    for r in run(
        "CALL db.idx.vector.queryNodes('SpecRequirement','embedding',4,vecf32($emb)) "
        "YIELD node, score WHERE node.workspace=$ws "
        "RETURN node.kind AS kind, node.name AS name, node.spec_section AS sec, score "
        "ORDER BY score DESC", {"emb": qv}
    ):
        print(f"    [{r['kind']:<14s}] {r['name']:<46s} {r['sec']:<8s}  score={r['score']:.3f}")

print("\n[done]")
