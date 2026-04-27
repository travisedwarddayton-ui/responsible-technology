"""
Idempotent DDL applicator for the Virtual Marker rules engine subgraph
in FalkorDB.

Reads SCHEMA.md (this directory) for the human spec; this file is the
machine-executable equivalent. Run order matters:

    1. Vector indexes (semantic recall)
    2. Range indexes (lookup + constraint prerequisite)
    3. UNIQUE constraints (require supporting range index)
    4. Verify

Re-running is a no-op. CI runs this on every merge to main.
"""

import sys
sys.path.insert(0, "/opt/mem-mcp")
import server

GRAPH_NAME = "workbench_memory"
db = server._db

# ── 1. Vector indexes (Cypher) ──────────────────────────────────────────
VECTOR_INDEXES = [
    ("Rule",            "embedding"),
    ("ReasonCode",      "embedding"),
    ("Reference",       "embedding"),
    ("Jurisdiction",    "embedding"),  # may not have embedding yet; ok if it errors
    ("SpecRequirement", "embedding"),
]

# ── 2. Range indexes ────────────────────────────────────────────────────
RANGE_INDEXES = [
    ("Rule",            "id"),
    ("Rule",            "workspace"),
    ("Rule",            "name"),
    ("Rule",            "status"),
    ("Rule",            "tier"),
    ("ReasonCode",      "code"),
    ("ReasonCode",      "workspace"),
    ("Reference",       "id"),
    ("Reference",       "source"),
    ("Reference",       "workspace"),
    ("Jurisdiction",    "code"),
    ("Jurisdiction",    "workspace"),
    ("ConceptRef",      "path"),
    ("ConceptRef",      "workspace"),
    ("SpecRequirement", "id"),
    ("SpecRequirement", "kind"),
    ("SpecRequirement", "workspace"),
]

# ── 3. UNIQUE constraints ───────────────────────────────────────────────
UNIQUE_CONSTRAINTS = [
    ("Rule",            "id"),
    ("ReasonCode",      "code"),
    ("Reference",       "id"),
    ("Jurisdiction",    "code"),
    ("SpecRequirement", "id"),
]

ok = lambda s: f"  \033[32m✓\033[0m {s}"
skip = lambda s: f"  \033[33m·\033[0m {s}"
fail = lambda s: f"  \033[31m✗\033[0m {s}"

print("[1/4] Vector indexes")
for label, prop in VECTOR_INDEXES:
    try:
        server._q(
            f"CREATE VECTOR INDEX FOR (n:{label}) ON (n.{prop}) "
            f"OPTIONS {{dimension: 768, similarityFunction: 'cosine'}}"
        )
        print(ok(f":{label}({prop}) — created"))
    except Exception as e:
        msg = str(e).lower()
        if "already" in msg or "exist" in msg:
            print(skip(f":{label}({prop}) — already present"))
        else:
            print(fail(f":{label}({prop}) — {e}"))

print("\n[2/4] Range indexes")
for label, prop in RANGE_INDEXES:
    try:
        server._q(f"CREATE INDEX FOR (n:{label}) ON (n.{prop})")
        print(ok(f":{label}({prop})"))
    except Exception as e:
        msg = str(e).lower()
        if "already" in msg or "exist" in msg:
            print(skip(f":{label}({prop}) — already present"))
        else:
            print(fail(f":{label}({prop}) — {e}"))

print("\n[3/4] UNIQUE constraints")
for label, prop in UNIQUE_CONSTRAINTS:
    try:
        r = db.execute_command(
            "GRAPH.CONSTRAINT", "CREATE", GRAPH_NAME,
            "UNIQUE", "NODE", label, "PROPERTIES", "1", prop,
        )
        print(ok(f"UNIQUE :{label}({prop}) — created [{r}]"))
    except Exception as e:
        msg = str(e).lower()
        if "already" in msg or "exist" in msg or "duplicate" in msg:
            print(skip(f"UNIQUE :{label}({prop}) — already present"))
        else:
            print(fail(f"UNIQUE :{label}({prop}) — {e}"))

print("\n[4/4] Verify")

want_vec = {(l, p) for l, p in VECTOR_INDEXES}
want_rng = {(l, p) for l, p in RANGE_INDEXES}
want_con = {(l, p) for l, p in UNIQUE_CONSTRAINTS}

have_vec = set()
have_rng = set()
have_con = set()

for r in server._q("CALL db.indexes()"):
    label = r.get("label")
    types = r.get("types", {})
    for prop in r.get("properties", []):
        prop_types = types.get(prop, []) if isinstance(types, dict) else []
        if "VECTOR" in prop_types:
            have_vec.add((label, prop))
        if "RANGE" in prop_types:
            have_rng.add((label, prop))

for r in server._q("CALL db.constraints()"):
    if r.get("type") != "UNIQUE":
        continue
    # FalkorDB's db.constraints() reports {label, properties}. Some
    # legacy constraints in this graph were registered with the two
    # fields swapped, so we autodetect: a node label always starts with
    # an uppercase letter, a property name (in our schema) doesn't.
    a = r.get("label") or ""
    b_list = r.get("properties") or []
    b = b_list[0] if b_list else ""
    if a and a[:1].isupper():           # canonical: label=NodeLabel, properties=[prop]
        node_label, prop = a, b
    else:                                # legacy reversed
        node_label, prop = b, a
    have_con.add((node_label, prop))

missing_vec = want_vec - have_vec
missing_rng = want_rng - have_rng
missing_con = want_con - have_con

def report(name, want, have, missing):
    print(f"  {name:<22s}  want {len(want):>2}  have {len(have):>2}  "
          f"missing {len(missing):>2}", end="")
    if missing:
        print(f"  → {sorted(missing)}")
    else:
        print()

report("Vector indexes",     want_vec, have_vec, missing_vec)
report("Range indexes",      want_rng, have_rng, missing_rng)
report("UNIQUE constraints", want_con, have_con, missing_con)

exit_code = 0
if missing_vec or missing_rng or missing_con:
    print("\n\033[31m[FAIL]\033[0m one or more DDL artefacts missing")
    exit_code = 1
else:
    print("\n\033[32m[OK]\033[0m DDL applied; live schema matches SCHEMA.md")

sys.exit(exit_code)
