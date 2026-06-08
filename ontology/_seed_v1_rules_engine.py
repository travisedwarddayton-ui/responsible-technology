# DEPRECATED (vm.workflows.pr_readiness D4): NJ-only seeder retained for
# historical reference. The canonical seeder is scripts/seed_ontology.py,
# which globs ontology/rules/states/*.yaml (all jurisdictions incl. US-PR)
# and is what scripts/bootstrap.py runs. Do not extend this file.
"""
Comprehensive v1 seeder for the Virtual Marker rules engine.

Reads YAML source-of-truth bundles from /home/darthship/responsible-technology/ontology/
and applies them to FalkorDB workspace=responsible-technology.

Seed order (matters — edges depend on targets):
  1. :Reference   (external authorities cited by rules)
  2. :ReasonCode  (taxonomy carried by rules)
  3. :Jurisdiction (governance scope) — already exists, skip if present
  4. :Rule        (with edges READS / MUTATES / CARRIES / GOVERNED_BY / CITES)

Idempotent: every node uses MERGE on id/code; running twice does not duplicate.
Existing v0 placeholder rules + reason codes are tombstoned first.
"""

import sys, json, hashlib
sys.path.insert(0, "/opt/mem-mcp")
import server
import yaml

WS = "responsible-technology"
ROOT = "/work/ontology"   # bind-mounted; see docker run command
ts = server._now_ms()

W = {"ws": WS}

# ─── helpers ──────────────────────────────────────────────────────────────

def load_bundle(path: str) -> list[dict]:
    """Load a bundled YAML file. Deep-merge defaults into each entry."""
    with open(path) as f:
        doc = yaml.safe_load(f)
    defaults = doc.get("defaults", {}) or {}
    key = next(k for k in doc if k != "defaults")
    entries = doc[key]
    out = []
    for e in entries:
        merged = {**defaults, **e}     # entry overrides defaults
        out.append(merged)
    return out

def emb(text: str) -> list[float]:
    return server._embed(text)

def run(cypher: str, params: dict | None = None):
    return server._q(cypher, {**(params or {}), **W})

def report(label: str, rows):
    print(f"  {label:<40s} {rows}")

# ─── 0. Tombstone v0 placeholder rules + reason codes ────────────────────

print("\n[0] Tombstoning v0 placeholders…")
v0_rule_ids = [
    "rule-velocity-24h-cap", "rule-utilisation-85-freeze",
    "rule-affordability-low-block", "rule-concentration-single-operator",
    "rule-kyc-expiring-soon",
]
v0_rc_ids = [
    "rc-afford-breach", "rc-velocity-spike", "rc-utilisation-high",
    "rc-concentration-high", "rc-kyc-expiring",
]
for rid in v0_rule_ids:
    run("MATCH (r:Rule {id: $rid, workspace: $ws}) DETACH DELETE r", {"rid": rid})
for rid in v0_rc_ids:
    run("MATCH (rc:ReasonCode {id: $rid, workspace: $ws}) DETACH DELETE rc", {"rid": rid})
print("    → cleared")

# ─── 1. References ────────────────────────────────────────────────────────

print("\n[1] Seeding :Reference nodes…")
refs = load_bundle(f"{ROOT}/references/_v1_references.yaml")
for r in refs:
    text = f"Reference {r['source']} — {r['title']}. {r.get('summary','')}"
    e = emb(text)
    run(
        """
        MERGE (w:Workspace {id: $ws})
        MERGE (ref:Reference {id: $id, workspace: $ws})
        SET ref.source        = $source,
            ref.title         = $title,
            ref.publisher     = $publisher,
            ref.published_at  = $published_at,
            ref.url           = $url,
            ref.summary       = $summary,
            ref.created_at    = $ts,
            ref.embedding     = vecf32($emb)
        MERGE (w)-[:CONTAINS]->(ref)
        """,
        {
            "id":           r["id"],
            "source":       r["source"],
            "title":        r["title"],
            "publisher":    r.get("publisher", ""),
            "published_at": str(r.get("published_at") or ""),
            "url":          r.get("url") or "",
            "summary":      r.get("summary", ""),
            "ts":           ts,
            "emb":          e,
        },
    )
print(f"    → {len(refs)} references")

# ─── 2. ReasonCodes ───────────────────────────────────────────────────────

print("\n[2] Seeding :ReasonCode nodes…")
rcs = load_bundle(f"{ROOT}/reason-codes/_all_reason_codes.yaml")
for rc in rcs:
    text = f"ReasonCode {rc['code']} — {rc['description']}"
    e = emb(text)
    run(
        """
        MERGE (w:Workspace {id: $ws})
        MERGE (rc:ReasonCode {code: $code, workspace: $ws})
        SET rc.description    = $description,
            rc.ecoa_category  = $ecoa_category,
            rc.created_at     = $ts,
            rc.embedding      = vecf32($emb)
        MERGE (w)-[:CONTAINS]->(rc)
        """,
        {
            "code":          rc["code"],
            "description":   rc["description"].strip(),
            "ecoa_category": rc.get("ecoa_category", "information_other"),
            "ts":            ts,
            "emb":           e,
        },
    )
print(f"    → {len(rcs)} reason codes")

# ─── 3. Jurisdiction (ensure US-NJ exists) ────────────────────────────────

print("\n[3] Ensuring :Jurisdiction US-NJ…")
run(
    """
    MERGE (w:Workspace {id: $ws})
    MERGE (j:Jurisdiction {code: 'US-NJ', workspace: $ws})
    ON CREATE SET j.name = 'New Jersey',
                  j.regulator = 'NJDGE',
                  j.created_at = $ts
    MERGE (w)-[:CONTAINS]->(j)
    """,
    {"ts": ts},
)

# ─── 4. Rules (with edges) ────────────────────────────────────────────────

print("\n[4] Seeding :Rule nodes with edges…")
rule_files = [
    "_v1_tier1_hard_limits.yaml",
    "_v1_tier2_velocity_affordability.yaml",
    "_v1_tier2_behavioural_markers.yaml",
    "_v1_tier2_compliance.yaml",
]

total_rules = 0
total_reads = 0
total_mutates = 0
total_carries = 0
total_governed = 0
total_cites = 0

for fname in rule_files:
    rules = load_bundle(f"{ROOT}/rules/{fname}")
    print(f"\n  ── {fname}  ({len(rules)} rules)")
    for r in rules:
        rule_id = r["id"]
        text = f"Rule {r['name']} — {r['description'].strip()} condition: {r['condition_dsl'].strip()}"
        e = emb(text)

        # Upsert :Rule
        run(
            """
            MERGE (w:Workspace {id: $ws})
            MERGE (rule:Rule {id: $id, workspace: $ws})
            SET rule.name                 = $name,
                rule.version              = $version,
                rule.status               = $status,
                rule.tier                 = $tier,
                rule.effect               = $effect,
                rule.priority             = $priority,
                rule.condition_dsl        = $condition_dsl,
                rule.effect_args          = $effect_args,
                rule.threshold_provenance = $provenance,
                rule.description          = $description,
                rule.jurisdiction_scope   = $juris_scope,
                rule.operator_scope       = $op_scope,
                rule.segment_scope        = $seg_scope,
                rule.shadow_until         = $shadow_until,
                rule.source_files         = $source_files,
                rule.created_at           = $ts,
                rule.embedding            = vecf32($emb)
            MERGE (w)-[:CONTAINS]->(rule)
            """,
            {
                "id":            rule_id,
                "name":          r["name"],
                "version":       r["version"],
                "status":        r["status"],
                "tier":          r["tier"],
                "effect":        r["effect"],
                "priority":      r["priority"],
                "condition_dsl": r["condition_dsl"].strip(),
                "effect_args":   json.dumps(r.get("effect_args") or {}),
                "provenance":    r["threshold_provenance"],
                "description":   r["description"].strip(),
                "juris_scope":   r.get("jurisdiction_scope", []) or [],
                "op_scope":      r.get("operator_scope", []) or [],
                "seg_scope":     r.get("segment_scope", []) or [],
                "shadow_until":  str(r.get("shadow_until") or ""),
                "source_files":  [f"ontology/rules/{fname}"],
                "ts":            ts,
                "emb":           e,
            },
        )
        total_rules += 1

        # READS edges → :Concept (or :Feature; we treat feature.X as :Concept Feature.X for v1)
        for ref in r.get("reads", []) or []:
            # ref like 'feature.deposit_calendar_density_30d' or 'person.kyc_status' or 'facility.current_limit'
            run(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MERGE (c:ConceptRef {path: $path, workspace: $ws})
                MERGE (rule)-[:READS]->(c)
                """,
                {"rid": rule_id, "path": ref},
            )
            total_reads += 1

        # MUTATES edges
        for m in r.get("mutates", []) or []:
            run(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MERGE (c:ConceptRef {path: $path, workspace: $ws})
                MERGE (rule)-[:MUTATES]->(c)
                """,
                {"rid": rule_id, "path": m},
            )
            total_mutates += 1

        # CARRIES edges → :ReasonCode
        for code in r.get("carries", []) or []:
            run(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (rc:ReasonCode {code: $code, workspace: $ws})
                MERGE (rule)-[:CARRIES]->(rc)
                """,
                {"rid": rule_id, "code": code},
            )
            total_carries += 1

        # GOVERNED_BY edges → :Jurisdiction
        for jc in r.get("jurisdiction_scope", []) or []:
            run(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (j:Jurisdiction {code: $code, workspace: $ws})
                MERGE (rule)-[:GOVERNED_BY]->(j)
                """,
                {"rid": rule_id, "code": jc},
            )
            total_governed += 1

        # CITES edges → :Reference (by source field, looked up from threshold_provenance + r.cites)
        cite_sources = list({r["threshold_provenance"], *(r.get("cites", []) or [])})
        for src in cite_sources:
            row = run(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (ref:Reference {source: $src, workspace: $ws})
                MERGE (rule)-[:CITES]->(ref)
                RETURN ref.id AS id
                """,
                {"rid": rule_id, "src": src},
            )
            if row:
                total_cites += 1

print(f"\n    → {total_rules} rules, {total_reads} READS, {total_mutates} MUTATES, "
      f"{total_carries} CARRIES, {total_governed} GOVERNED_BY, {total_cites} CITES")

# ─── 5. Verification ──────────────────────────────────────────────────────

print("\n[5] Verification…")
report("Rule count",       run("MATCH (r:Rule) WHERE r.workspace=$ws RETURN count(r) AS n")[0]["n"])
report("ReasonCode count", run("MATCH (rc:ReasonCode) WHERE rc.workspace=$ws RETURN count(rc) AS n")[0]["n"])
report("Reference count",  run("MATCH (ref:Reference) WHERE ref.workspace=$ws RETURN count(ref) AS n")[0]["n"])
report("ConceptRef count", run("MATCH (c:ConceptRef) WHERE c.workspace=$ws RETURN count(c) AS n")[0]["n"])
report("Edge counts",      run(
    "MATCH (r:Rule)-[e]->(x) WHERE r.workspace=$ws RETURN type(e) AS rel, count(*) AS n ORDER BY n DESC"
))

print("\n[6] Sample recall (semantic):")
for q in ["chasing losses with deposits",
          "structuring deposits below SAR",
          "self-exclusion cooling off",
          "decline doesn't mean what people think"]:
    hits = server.recall(q, k=3, kind="Rule", workspace=WS, rerank=True)
    print(f"\n  Q: {q!r}")
    for h in hits:
        print(f"    → {h.get('name','?'):<40s}  score={h.get('score',0):.3f}")

print("\n[done]")
