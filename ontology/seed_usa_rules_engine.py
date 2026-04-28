"""
Production seeder for the Virtual Marker USA rules engine
=========================================================

Loads the source-grounded ruleset (50 states + federal cross-cutting layer)
into FalkorDB, where the live VM Decision Service reads from.

Source of truth:
  ontology/rules/states/us-{xx}.yaml         (50 files)
  ontology/rules/federal/us-fed.yaml         (1 file)
  ontology/references/states/us-{xx}.yaml    (50 files)
  ontology/references/federal/us-fed.yaml    (1 file)

Target:
  FalkorDB graph:   $VM_FALKOR_GRAPH      (default: vm)
  Workspace:        $VM_WORKSPACE         (default: responsible-technology)
  Embedding model:  $VM_EMBED_MODEL @ $VM_EMBED_BASE_URL

Order matters (edges depend on targets):
  0. Tombstone deprecated v1 baseline rules (R001-R041)
  1. :Reference         (one node per reference_set, with sections rolled up)
  2. :Jurisdiction      (US-AK, US-AL, ..., US-WY, US-FED — derived from rules)
  3. :ReasonCode        (derived from every unique `carries` string)
  4. :Rule              (with READS / MUTATES / CARRIES / GOVERNED_BY / CITES edges)

Idempotent — every node uses MERGE on its natural key. Re-runnable to refresh.

Run:
    docker cp ontology vm-service:/tmp/ontology_seed
    docker exec vm-service python /tmp/ontology_seed/seed_usa_rules_engine.py
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import time
from typing import Iterable

import requests
import yaml
from falkordb import FalkorDB


# ── Config ──────────────────────────────────────────────────────────────────

WS               = os.getenv("VM_WORKSPACE", "responsible-technology")
FALKOR_HOST      = os.getenv("VM_FALKOR_HOST", "vmfalkor")
FALKOR_PORT      = int(os.getenv("VM_FALKOR_PORT", "6379"))
FALKOR_GRAPH     = os.getenv("VM_FALKOR_GRAPH", "vm")
EMBED_BASE_URL   = os.getenv("VM_EMBED_BASE_URL", "http://workbench:8081/v1")
EMBED_MODEL      = os.getenv("VM_EMBED_MODEL", "jina-code-v2")

# Where the seeder finds YAML on disk (inside the container).
ONTOLOGY_ROOT    = os.getenv("VM_ONTOLOGY_ROOT", "/tmp/ontology_seed")

# v1 baseline rule IDs that must be tombstoned before reseeding.
# The full v1 set is *every* rule whose id matches /^R\d+$/ (no hyphen).
# Production format is R-XX-NNN (e.g., R-NJ-001, R-FED-001), so we tombstone
# anything that doesn't match the new prefix scheme.


# ── FalkorDB helpers ────────────────────────────────────────────────────────

_db = FalkorDB(host=FALKOR_HOST, port=FALKOR_PORT)
_g  = _db.select_graph(FALKOR_GRAPH)


def q(cypher: str, params: dict | None = None):
    res = _g.query(cypher, {**(params or {}), "ws": WS})
    return res.result_set


def now_ms() -> int:
    return int(time.time() * 1000)


# ── Embedding helper ────────────────────────────────────────────────────────

_session = requests.Session()


def embed(text: str) -> list[float]:
    """Call the local Jina-code-v2 embedding service. 768-dim output."""
    text = (text or "").strip()
    if not text:
        text = "(empty)"
    # Truncate hard at ~6000 chars to stay well under 8192 token context.
    if len(text) > 6000:
        text = text[:6000]
    r = _session.post(
        f"{EMBED_BASE_URL}/embeddings",
        json={"model": EMBED_MODEL, "input": text},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["data"][0]["embedding"]


# ── YAML loaders ────────────────────────────────────────────────────────────

def load_rules_files() -> list[tuple[str, str, dict]]:
    """Yield (relpath, jurisdiction_code, rule_dict_with_defaults_merged).

    Layered rule sources:
      rules/core/*.yaml      — jurisdiction-agnostic credit-decisioning core
                               (R001-R133 — what Virtual Marker actually does)
      rules/states/us-*.yaml — per-state regulatory compliance overlay
      rules/federal/us-*.yaml — federal cross-cutting regulatory overlay
    Both layers run in the same evaluator pass; core rules govern credit
    risk, regulatory rules govern compliance constraints.
    """
    out: list[tuple[str, str, dict]] = []
    core_files    = sorted(glob.glob(f"{ONTOLOGY_ROOT}/rules/core/*.yaml"))
    state_files   = sorted(glob.glob(f"{ONTOLOGY_ROOT}/rules/states/us-*.yaml"))
    federal_files = sorted(glob.glob(f"{ONTOLOGY_ROOT}/rules/federal/us-*.yaml"))
    for f in core_files + state_files + federal_files:
        with open(f) as fh:
            doc = yaml.safe_load(fh)
        if not isinstance(doc, dict):
            continue
        defaults = doc.get("defaults", {}) or {}
        rules    = doc.get("rules", []) or []
        base = os.path.basename(f)
        # State/federal: derive jurisdiction from filename (us-ak.yaml → US-AK).
        # Core: jurisdiction-agnostic; tag with sentinel "US-CORE".
        if "/rules/core/" in f:
            juris_code = "US-CORE"
        else:
            m = re.match(r"us-([a-z]+)\.yaml$", base)
            juris_code = f"US-{m.group(1).upper()}" if m else "US-UNKNOWN"
        relpath = os.path.relpath(f, ONTOLOGY_ROOT)
        for r in rules:
            merged = {**defaults, **r}
            out.append((relpath, juris_code, merged))
    return out


def _normalize_legacy_section(entry) -> dict:
    """The legacy `references:` schema lists sections_cited as bare strings,
    e.g. 'AR-CGR-5.110(2)(b)   — wallet self-restriction floor'. Convert to
    {id, topic} so downstream code is uniform."""
    if isinstance(entry, dict):
        return entry
    s = str(entry).strip()
    # Split on em-dash with optional surrounding whitespace
    for sep in [" — ", " - ", "—", " – "]:
        if sep in s:
            sid, _, topic = s.partition(sep)
            return {"id": sid.strip(), "topic": topic.strip()}
    # No separator — whole string is the id
    return {"id": s.split()[0] if s else "", "topic": s}


def load_reference_files() -> list[tuple[str, str, dict]]:
    """Yield (relpath, set_name, normalized_payload).

    Handles two on-disk schemas:
      A) Newer `reference_sets:` dict (16 jurisdictions incl. federal)
      B) Legacy   `references:` list   (35 state jurisdictions)
    Both are normalized into the same {instrument, short_name, publisher,
    canonical_url, sections_cited:[{id,topic},...]} shape.
    """
    out: list[tuple[str, str, dict]] = []
    state_refs   = sorted(glob.glob(f"{ONTOLOGY_ROOT}/references/states/us-*.yaml"))
    federal_refs = sorted(glob.glob(f"{ONTOLOGY_ROOT}/references/federal/us-*.yaml"))
    for f in state_refs + federal_refs:
        with open(f) as fh:
            doc = yaml.safe_load(fh)
        if not isinstance(doc, dict):
            continue
        relpath = os.path.relpath(f, ONTOLOGY_ROOT)

        # Schema A — newer reference_sets dict
        rs = doc.get("reference_sets", {}) or {}
        for set_name, payload in rs.items():
            if not isinstance(payload, dict):
                continue
            sections = [
                _normalize_legacy_section(s)
                for s in (payload.get("sections_cited", []) or [])
            ]
            out.append((relpath, set_name, {
                "instrument":    payload.get("instrument", set_name),
                "short_name":    payload.get("short_name", set_name),
                "publisher":     payload.get("publisher", ""),
                "canonical_url": payload.get("canonical_url", "")
                                  or payload.get("url", ""),
                "sections_cited": sections,
            }))

        # Schema B — legacy references list
        refs = doc.get("references", []) or []
        for entry in refs:
            if not isinstance(entry, dict):
                continue
            set_name = entry.get("id") or entry.get("source") or entry.get("title", "")
            if not set_name:
                continue
            sections = [
                _normalize_legacy_section(s)
                for s in (entry.get("sections_cited", []) or [])
            ]
            out.append((relpath, set_name, {
                "instrument":    entry.get("title", set_name),
                "short_name":    entry.get("source", set_name),
                "publisher":     entry.get("publisher", ""),
                "canonical_url": entry.get("url", ""),
                "sections_cited": sections,
            }))
    return out


# ── Step 0: Tombstone v1 baseline ───────────────────────────────────────────

def tombstone_v1():
    """No-op. The seeder previously tombstoned every rule whose id didn't use
    the new R-XX-NNN format, but that wrongly deleted the jurisdiction-agnostic
    credit-decisioning rules (R001-R133) that ARE the Virtual Marker patent's
    core logic. Those now live under rules/core/*.yaml and are seeded normally.
    No automatic deletion happens here; if rules need removal, do it explicitly."""
    print("\n[0] Tombstone step (no-op — core credit rules R001-R133 are kept by design).")


# ── Step 1: References ──────────────────────────────────────────────────────

def seed_references(ref_payloads):
    """One :Reference node per reference_set. The set's sections_cited
    list is concatenated into the description so the embedding captures
    what sections the reference covers (used by Tier-3 retrieval)."""
    print(f"\n[1] Seeding :Reference nodes ({len(ref_payloads)} reference_sets)…")
    seeded = 0
    section_index: dict[str, set[str]] = {}  # short_name → {section ids}
    for relpath, set_name, payload in ref_payloads:
        instrument = payload.get("instrument", set_name)
        short_name = payload.get("short_name", set_name)
        publisher  = payload.get("publisher", "")
        url        = payload.get("canonical_url", "")
        sections   = payload.get("sections_cited", []) or []
        section_ids = [str(s.get("id", "")) for s in sections if isinstance(s, dict)]
        section_topics = "; ".join(
            f"{s.get('id','')} — {s.get('topic','')}"
            for s in sections if isinstance(s, dict)
        )[:4500]
        summary = (
            f"{instrument} ({short_name}). "
            f"Publisher: {publisher}. "
            f"{len(sections)} sections cited: {section_topics}"
        )
        text = f"Reference {short_name} — {instrument}. {summary}"
        e = embed(text)
        q(
            """
            MERGE (w:Workspace {id: $ws})
            MERGE (ref:Reference {id: $id, workspace: $ws})
            SET ref.source        = $short_name,
                ref.short_name    = $short_name,
                ref.title         = $instrument,
                ref.publisher     = $publisher,
                ref.url           = $url,
                ref.summary       = $summary,
                ref.set_name      = $set_name,
                ref.source_file   = $source_file,
                ref.section_ids   = $section_ids,
                ref.created_at    = $ts,
                ref.embedding     = vecf32($emb)
            MERGE (w)-[:CONTAINS]->(ref)
            """,
            {
                "id":          set_name,
                "short_name":  short_name,
                "instrument":  instrument,
                "publisher":   publisher,
                "url":         url,
                "summary":     summary,
                "set_name":    set_name,
                "source_file": relpath,
                "section_ids": section_ids,
                "ts":          now_ms(),
                "emb":         e,
            },
        )
        section_index.setdefault(short_name, set()).update(section_ids)
        seeded += 1
        if seeded % 25 == 0:
            print(f"    ··· {seeded}/{len(ref_payloads)}")
    print(f"    → {seeded} :Reference nodes upserted")
    return section_index


# ── Step 2: Jurisdictions ───────────────────────────────────────────────────

US_STATE_NAMES = {
    "AK": "Alaska", "AL": "Alabama", "AR": "Arkansas", "AZ": "Arizona",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "IA": "Iowa", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "MA": "Massachusetts", "MD": "Maryland", "ME": "Maine",
    "MI": "Michigan", "MN": "Minnesota", "MO": "Missouri",
    "MS": "Mississippi", "MT": "Montana", "NC": "North Carolina",
    "ND": "North Dakota", "NE": "Nebraska", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NV": "Nevada",
    "NY": "New York", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VA": "Virginia", "VT": "Vermont", "WA": "Washington",
    "WI": "Wisconsin", "WV": "West Virginia", "WY": "Wyoming",
    "FED": "United States Federal",
}


def seed_jurisdictions(juris_codes: Iterable[str]):
    print(f"\n[2] Seeding :Jurisdiction nodes…")
    codes = sorted(set(juris_codes))
    for code in codes:
        suffix = code.split("-", 1)[-1]
        name = US_STATE_NAMES.get(suffix, suffix)
        q(
            """
            MERGE (w:Workspace {id: $ws})
            MERGE (j:Jurisdiction {code: $code, workspace: $ws})
            ON CREATE SET j.name = $name, j.created_at = $ts
            ON MATCH  SET j.name = $name
            MERGE (w)-[:CONTAINS]->(j)
            """,
            {"code": code, "name": name, "ts": now_ms()},
        )
    print(f"    → {len(codes)} :Jurisdiction nodes upserted ({codes[:6]}{' …' if len(codes)>6 else ''})")


# ── Step 3: ReasonCodes ─────────────────────────────────────────────────────

def seed_reason_codes(carries_codes: Iterable[str]):
    print(f"\n[3] Seeding :ReasonCode nodes…")
    codes = sorted(set(c for c in carries_codes if c))
    for code in codes:
        # Best-effort human description from the symbolic code.
        descr = code.replace("_", " ").title()
        e = embed(f"ReasonCode {code} — {descr}")
        q(
            """
            MERGE (w:Workspace {id: $ws})
            MERGE (rc:ReasonCode {code: $code, workspace: $ws})
            ON CREATE SET rc.description    = $descr,
                          rc.ecoa_category  = 'information_other',
                          rc.created_at     = $ts,
                          rc.embedding      = vecf32($emb)
            ON MATCH  SET rc.embedding      = vecf32($emb)
            MERGE (w)-[:CONTAINS]->(rc)
            """,
            {"code": code, "descr": descr, "ts": now_ms(), "emb": e},
        )
    print(f"    → {len(codes)} :ReasonCode nodes upserted")


# ── Step 4: Rules + edges ───────────────────────────────────────────────────

def _normalize_cite(cite: str) -> str:
    return cite.strip()


def seed_rules(rules: list[tuple[str, str, dict]]):
    print(f"\n[4] Seeding :Rule nodes ({len(rules)} rules)…")
    counters = {"rules": 0, "READS": 0, "MUTATES": 0, "CARRIES": 0,
                "GOVERNED_BY": 0, "CITES": 0}
    cite_misses: list[tuple[str, str]] = []  # (rule_id, cite) — will report
    started = time.time()

    for relpath, juris_code, r in rules:
        rid = r["id"]
        text = (
            f"Rule {r['name']} (tier {r['tier']}, effect {r['effect']}, "
            f"jurisdiction {juris_code}). {r.get('description','').strip()} "
            f"Threshold: {r.get('threshold_provenance','')}. "
            f"Condition: {r['condition_dsl'].strip()}"
        )
        e = embed(text)

        juris_scope = r.get("jurisdiction_scope") or [juris_code]
        if juris_code not in juris_scope:
            juris_scope = list(juris_scope) + [juris_code]

        q(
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
                "id":            rid,
                "name":          r["name"],
                "version":       int(r.get("version", 1)),
                "status":        r.get("status", "shadow"),
                "tier":          int(r["tier"]),
                "effect":        r["effect"],
                "priority":      int(r["priority"]),
                "condition_dsl": r["condition_dsl"].strip(),
                "effect_args":   json.dumps(r.get("effect_args") or {}),
                "provenance":    r.get("threshold_provenance", ""),
                "description":   r.get("description", "").strip(),
                "juris_scope":   list(juris_scope),
                "op_scope":      list(r.get("operator_scope", []) or []),
                "seg_scope":     list(r.get("segment_scope", []) or []),
                "shadow_until":  str(r.get("shadow_until") or ""),
                "source_files":  [relpath],
                "ts":            now_ms(),
                "emb":           e,
            },
        )
        counters["rules"] += 1

        for ref in r.get("reads", []) or []:
            q(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MERGE (c:ConceptRef {path: $path, workspace: $ws})
                MERGE (rule)-[:READS]->(c)
                """,
                {"rid": rid, "path": ref},
            )
            counters["READS"] += 1

        for m in r.get("mutates", []) or []:
            q(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MERGE (c:ConceptRef {path: $path, workspace: $ws})
                MERGE (rule)-[:MUTATES]->(c)
                """,
                {"rid": rid, "path": m},
            )
            counters["MUTATES"] += 1

        for code in r.get("carries", []) or []:
            q(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (rc:ReasonCode {code: $code, workspace: $ws})
                MERGE (rule)-[:CARRIES]->(rc)
                """,
                {"rid": rid, "code": code},
            )
            counters["CARRIES"] += 1

        for jc in juris_scope:
            q(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (j:Jurisdiction {code: $code, workspace: $ws})
                MERGE (rule)-[:GOVERNED_BY]->(j)
                """,
                {"rid": rid, "code": jc},
            )
            counters["GOVERNED_BY"] += 1

        # CITES: the rule's `cites` list contains section ids like
        # "AK-Stat-11.66.210" or "NJAC-13:69O-1.2". We try two matches:
        #   (1) a :Reference whose section_ids contains the cite (preferred)
        #   (2) a :Reference whose source/short_name == cite (legacy)
        for cite in r.get("cites", []) or []:
            cite = _normalize_cite(cite)
            rows = q(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (ref:Reference {workspace: $ws})
                WHERE $cite IN ref.section_ids
                   OR ref.source = $cite
                   OR ref.short_name = $cite
                MERGE (rule)-[:CITES]->(ref)
                RETURN ref.id AS id
                """,
                {"rid": rid, "cite": cite},
            )
            if rows:
                counters["CITES"] += len(rows)
            else:
                cite_misses.append((rid, cite))

        if counters["rules"] % 50 == 0:
            elapsed = time.time() - started
            rate = counters["rules"] / max(elapsed, 0.001)
            eta  = (len(rules) - counters["rules"]) / max(rate, 0.001)
            print(f"    ··· {counters['rules']}/{len(rules)} rules  "
                  f"({rate:.1f}/s, ETA {eta:.0f}s)")

    print(f"\n    → {counters['rules']} :Rule nodes")
    for k in ("READS", "MUTATES", "CARRIES", "GOVERNED_BY", "CITES"):
        print(f"      {k:<12s} edges: {counters[k]}")
    if cite_misses:
        print(f"\n    ⚠ {len(cite_misses)} cites had no matching :Reference "
              f"(first 10 shown)")
        for rid, cite in cite_misses[:10]:
            print(f"      {rid} → {cite}")
    return counters, cite_misses


# ── Step 5: Verification ────────────────────────────────────────────────────

def verify():
    print("\n[5] Verification…")
    rows = q("MATCH (n) WHERE n.workspace=$ws "
             "RETURN labels(n)[0] AS label, count(n) AS n ORDER BY n DESC")
    for label, n in rows:
        print(f"    {label:<20s} {n}")
    print()
    rows = q("MATCH (r:Rule) WHERE r.workspace=$ws "
             "RETURN r.tier AS tier, r.effect AS effect, count(*) AS n "
             "ORDER BY tier, effect")
    for tier, effect, n in rows:
        print(f"    tier {tier} {effect:<18s} {n}")
    print()
    rows = q("MATCH (r:Rule)-[e]->(x) WHERE r.workspace=$ws "
             "RETURN type(e) AS rel, labels(x)[0] AS target, count(*) AS n "
             "ORDER BY n DESC")
    for rel, target, n in rows:
        print(f"    {rel:<14s} → {target:<14s} {n}")


# ── Main ────────────────────────────────────────────────────────────────────

def relink_cites(rules: list[tuple[str, str, dict]]):
    """Iterate every rule and re-MERGE :CITES edges to :Reference. Used after
    the :Reference set has been updated/extended so existing :Rule nodes
    pick up the new citations without re-embedding."""
    print(f"\n[*] Re-linking CITES edges for {len(rules)} rules…")
    linked, missed = 0, []
    for _, _, r in rules:
        rid = r["id"]
        for cite in r.get("cites", []) or []:
            cite = cite.strip()
            rows = q(
                """
                MATCH (rule:Rule {id: $rid, workspace: $ws})
                MATCH (ref:Reference {workspace: $ws})
                WHERE $cite IN ref.section_ids
                   OR ref.source = $cite
                   OR ref.short_name = $cite
                MERGE (rule)-[:CITES]->(ref)
                RETURN ref.id AS id
                """,
                {"rid": rid, "cite": cite},
            )
            if rows:
                linked += len(rows)
            else:
                missed.append((rid, cite))
    print(f"    → {linked} CITES edges linked, {len(missed)} cites unmatched")
    return linked, missed


def main():
    print(f"USA rules engine production seed")
    print(f"  workspace = {WS}")
    print(f"  graph     = {FALKOR_GRAPH} @ {FALKOR_HOST}:{FALKOR_PORT}")
    print(f"  ontology  = {ONTOLOGY_ROOT}")
    print(f"  embed     = {EMBED_MODEL} @ {EMBED_BASE_URL}")

    mode = os.getenv("VM_SEED_MODE", "full")  # 'full' | 'refs_only' | 'relink_cites'
    print(f"  mode      = {mode}")

    rules_data = load_rules_files()
    refs_data  = load_reference_files()
    print(f"\n  loaded {len(rules_data)} rules across "
          f"{len({j for _, j, _ in rules_data})} jurisdictions")
    print(f"  loaded {len(refs_data)} reference_sets (both schemas)")

    if mode == "refs_only":
        seed_references(refs_data)
        relink_cites(rules_data)
        verify()
        return 0

    if mode == "relink_cites":
        relink_cites(rules_data)
        verify()
        return 0

    tombstone_v1()
    seed_references(refs_data)
    seed_jurisdictions({j for _, j, _ in rules_data})
    seed_reason_codes({c for _, _, r in rules_data for c in (r.get("carries") or [])})
    counters, misses = seed_rules(rules_data)
    verify()

    print(f"\n✅ Seed complete in {time.strftime('%H:%M:%S')}")
    if misses:
        print(f"⚠ {len(misses)} cite-string lookups missed — review printed sample")
    return 0


if __name__ == "__main__":
    sys.exit(main())
