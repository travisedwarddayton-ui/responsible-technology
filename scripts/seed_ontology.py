"""Seed :Rule + :ReasonCode + :Reference + :SpecRequirement into FalkorDB
from the YAML source-of-truth. Standalone (no workbench dependency).

Embedding strategy:
  - If VM_EMBED_BASE_URL is set, call OpenAI-compatible /v1/embeddings
    (model from VM_EMBED_MODEL, default nomic-embed-text).
  - Otherwise, write None for embedding and warn — vector recall won't
    work but everything else does.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import time
from typing import Any

import yaml

ROOT = pathlib.Path(__file__).parent.parent

# Single source of truth for jurisdiction metadata. Used by:
#   - the FalkorDB seeder below (creates :Jurisdiction nodes)
#   - bootstrap.py (seeds Postgres ref.jurisdictions from the same dict)
JURISDICTIONS_REGISTRY: dict[str, tuple[str, str]] = {
    "US-AK": ("Alaska", "AK Dept of Public Safety"),
    "US-AL": ("Alabama", "AL Attorney General"),
    "US-AR": ("Arkansas", "Arkansas Racing Commission"),
    "US-AZ": ("Arizona", "Arizona Dept of Gaming"),
    "US-CA": ("California", "CA Bureau of Gambling Control"),
    "US-CO": ("Colorado", "Colorado Limited Gaming Control Commission"),
    "US-CT": ("Connecticut", "CT Dept of Consumer Protection — Gaming Division"),
    "US-DC": ("District of Columbia", "DC Office of Lottery and Gaming"),
    "US-DE": ("Delaware", "Delaware Lottery"),
    "US-FED": ("US Federal", "BSA/FinCEN/ECOA/FCRA/EFTA/GLBA/OFAC/IGRA/Wire/UIGEA"),
    "US-FL": ("Florida", "FL Gaming Control Commission / Seminole Compact"),
    "US-GA": ("Georgia", "Georgia Lottery Corporation"),
    "US-HI": ("Hawaii", "Hawaii (no licensed gaming)"),
    "US-IA": ("Iowa", "Iowa Racing and Gaming Commission"),
    "US-ID": ("Idaho", "Idaho State Lottery"),
    "US-IL": ("Illinois", "Illinois Gaming Board"),
    "US-IN": ("Indiana", "Indiana Gaming Commission"),
    "US-KS": ("Kansas", "Kansas Racing and Gaming Commission"),
    "US-KY": ("Kentucky", "Kentucky Horse Racing Commission"),
    "US-LA": ("Louisiana", "Louisiana Gaming Control Board"),
    "US-MA": ("Massachusetts", "Massachusetts Gaming Commission"),
    "US-MD": ("Maryland", "Maryland Lottery and Gaming"),
    "US-ME": ("Maine", "Maine Gambling Control Unit"),
    "US-MI": ("Michigan", "Michigan Gaming Control Board"),
    "US-MN": ("Minnesota", "MN Department of Public Safety — AGED"),
    "US-MO": ("Missouri", "Missouri Gaming Commission"),
    "US-MS": ("Mississippi", "Mississippi Gaming Commission"),
    "US-MT": ("Montana", "Montana Department of Justice — Gambling Control"),
    "US-NC": ("North Carolina", "NC State Lottery Commission"),
    "US-ND": ("North Dakota", "ND Office of Attorney General — Gaming"),
    "US-NE": ("Nebraska", "Nebraska Racing and Gaming Commission"),
    "US-NH": ("New Hampshire", "NH Lottery Commission"),
    "US-NJ": ("New Jersey", "NJDGE"),
    "US-NM": ("New Mexico", "NM Gaming Control Board"),
    "US-NV": ("Nevada", "Nevada Gaming Control Board"),
    "US-NY": ("New York", "NY State Gaming Commission"),
    "US-OH": ("Ohio", "Ohio Casino Control Commission"),
    "US-OK": ("Oklahoma", "OK Horse Racing Commission / Tribal Compacts"),
    "US-OR": ("Oregon", "Oregon Lottery"),
    "US-PA": ("Pennsylvania", "PA Gaming Control Board"),
    "US-PR": ("Puerto Rico", "Comisión de Juegos del Gobierno de Puerto Rico"),
    "US-RI": ("Rhode Island", "RI Lottery"),
    "US-SC": ("South Carolina", "SC Department of Revenue — Bingo Tax"),
    "US-SD": ("South Dakota", "SD Commission on Gaming"),
    "US-TN": ("Tennessee", "TN Sports Wagering Council"),
    "US-TX": ("Texas", "TX Racing Commission / Lottery"),
    "US-UT": ("Utah", "Utah (gambling prohibited)"),
    "US-VA": ("Virginia", "Virginia Lottery"),
    "US-VT": ("Vermont", "VT Department of Liquor and Lottery"),
    "US-WA": ("Washington", "Washington State Gambling Commission"),
    "US-WI": ("Wisconsin", "WI Department of Administration — Tribal Gaming"),
    "US-WV": ("West Virginia", "WV Lottery"),
    "US-WY": ("Wyoming", "Wyoming Gaming Commission"),
}

EMBED_BASE_URL = os.getenv("VM_EMBED_BASE_URL")
EMBED_MODEL    = os.getenv("VM_EMBED_MODEL", "nomic-embed-text")
EMBED_API_KEY  = os.getenv("VM_EMBED_API_KEY", "not-needed")

_warned = {"embed": False}


def _embed(text: str) -> list[float] | None:
    if not EMBED_BASE_URL:
        if not _warned["embed"]:
            print("   (no VM_EMBED_BASE_URL — skipping embeddings, vector recall disabled)")
            _warned["embed"] = True
        return None
    try:
        from openai import OpenAI
        c = OpenAI(base_url=EMBED_BASE_URL, api_key=EMBED_API_KEY)
        r = c.embeddings.create(model=EMBED_MODEL, input=text)
        return list(r.data[0].embedding)
    except Exception as e:
        if not _warned["embed"]:
            print(f"   embedding endpoint failed: {e} — falling back to None")
            _warned["embed"] = True
        return None


def _load_bundle(path: pathlib.Path, key: str) -> list[dict]:
    doc = yaml.safe_load(path.read_text()) or {}
    defaults = doc.get("defaults", {}) or {}
    return [{**defaults, **e} for e in doc.get(key, [])]


def run(*, graph, workspace: str) -> dict[str, int]:
    """Apply ontology YAMLs into FalkorDB graph. Returns counts."""
    counts = {"references": 0, "reason_codes": 0, "rules": 0,
              "spec_requirements": 0, "edges": 0}

    def q(cypher: str, params: dict | None = None):
        return graph.query(cypher, params or {})

    ts = int(time.time() * 1000)
    W = {"ws": workspace}

    # Workspace root
    q("MERGE (w:Workspace {id: $ws}) ON CREATE SET w.created_at = $ts",
      {**W, "ts": ts})

    # ── References ──
    # Load three sources, handle two schemas:
    #   (a) ontology/references/_v1_references.yaml      — list-schema
    #   (b) ontology/references/states/us-*.yaml         — list OR dict schema
    #   (c) ontology/references/federal/us-*.yaml        — dict-schema (reference_sets)
    # For dict-schema files, expand each `sections_cited` entry into its own
    # :Reference node so rules' `cites:` arrays match by section id (e.g.
    # "NJAC-13:69O-1.4", "31-USC-5311").

    def _expand_reference_set(set_id, set_data):
        """Yield :Reference dicts from a reference_sets entry."""
        instrument = set_data.get("instrument", "") or ""
        publisher  = set_data.get("publisher", "") or ""
        url        = set_data.get("canonical_url", "") or ""
        # Parent reference set
        yield {
            "id": set_id,
            "source": set_id,
            "title": instrument or set_id,
            "publisher": publisher,
            "url": url,
            "summary": (set_data.get("raw_text") or "")[:1000],
            "published_at": "",
        }
        # Each cited section
        for sect in set_data.get("sections_cited") or []:
            if isinstance(sect, dict):
                sid = sect.get("id")
                topic = sect.get("topic", "") or ""
            else:
                sid = sect
                topic = ""
            if not sid:
                continue
            yield {
                "id": sid,
                "source": sid,
                "title": f"{instrument} — {sid}" if instrument else sid,
                "publisher": publisher,
                "url": url,
                "summary": topic,
                "published_at": "",
            }

    ref_paths = [ROOT / "ontology/references/_v1_references.yaml"]
    for d in [ROOT / "ontology/references/states", ROOT / "ontology/references/federal"]:
        if d.is_dir():
            ref_paths.extend(sorted(d.glob("*.yaml")))

    refs_by_id = {}
    for p in ref_paths:
        if not p.exists():
            continue
        doc = yaml.safe_load(p.read_text()) or {}
        # List-schema
        for r in doc.get("references", []) or []:
            r.setdefault("source", r.get("id"))
            if r.get("id"):
                refs_by_id[r["id"]] = r
        # Dict-schema
        for set_id, set_data in (doc.get("reference_sets") or {}).items():
            for r in _expand_reference_set(set_id, set_data):
                refs_by_id[r["id"]] = r

    for r in refs_by_id.values():
        title = str(r.get("title") or r.get("id", ""))
        src   = str(r.get("source") or r.get("id", ""))
        e = _embed(f"Reference {src} — {title}. {r.get('summary','')}")
        q("""
            MATCH (w:Workspace {id: $ws})
            MERGE (ref:Reference {id: $id, workspace: $ws})
            SET ref.source = $source, ref.title = $title,
                ref.publisher = $publisher,
                ref.published_at = $published_at,
                ref.url = $url, ref.summary = $summary,
                ref.created_at = $ts
            """ + (", ref.embedding = vecf32($emb)" if e else "") + """
            MERGE (w)-[:CONTAINS]->(ref)
            """, {
                **W, "id": r["id"], "source": src, "title": title,
                "publisher": str(r.get("publisher") or ""),
                "published_at": str(r.get("published_at") or ""),
                "url": str(r.get("url") or ""),
                "summary": str(r.get("summary") or "")[:2000],
                "ts": ts, **({"emb": e} if e else {}),
        })
        counts["references"] += 1

    # ── Reason codes ──
    rcs = _load_bundle(ROOT / "ontology/reason-codes/_all_reason_codes.yaml", "reason_codes")
    for rc in rcs:
        desc = (rc.get("description") or "").strip()
        e = _embed(f"ReasonCode {rc['code']} — {desc}")
        q("""
            MATCH (w:Workspace {id: $ws})
            MERGE (c:ReasonCode {code: $code, workspace: $ws})
            SET c.description = $desc, c.ecoa_category = $ecoa,
                c.created_at = $ts
            """ + (", c.embedding = vecf32($emb)" if e else "") + """
            MERGE (w)-[:CONTAINS]->(c)
            """, {
                **W, "code": rc["code"], "desc": desc,
                "ecoa": rc.get("ecoa_category", "information_other"),
                "ts": ts, **({"emb": e} if e else {}),
        })
        counts["reason_codes"] += 1

    # ── Jurisdictions ──
    # Pre-create the well-known nodes so they have name + regulator metadata.
    # JURISDICTIONS lives at module level (see top of file) — bootstrap.py
    # imports it to seed Postgres ref.jurisdictions from the same source.
    JURISDICTIONS = JURISDICTIONS_REGISTRY
    for code, (name, regulator) in JURISDICTIONS.items():
        q("""
            MATCH (w:Workspace {id: $ws})
            MERGE (j:Jurisdiction {code: $code, workspace: $ws})
            ON CREATE SET j.name = $name, j.regulator = $regulator,
                          j.created_at = $ts
            ON MATCH  SET j.name = $name, j.regulator = $regulator
            MERGE (w)-[:CONTAINS]->(j)
        """, {**W, "code": code, "name": name, "regulator": regulator, "ts": ts})

    # ── Rules + edges ──
    # Load production source-grounded rules: jurisdiction-agnostic core +
    # 50 state regulatory overlays + federal cross-cutting layer.
    # The legacy v1 baseline files (_v1_*.yaml) are deprecated and excluded.
    rule_files = (
        sorted((ROOT / "ontology/rules/core").glob("*.yaml"))
        + sorted((ROOT / "ontology/rules/states").glob("us-*.yaml"))
        + sorted((ROOT / "ontology/rules/federal").glob("us-*.yaml"))
    )
    for rf in rule_files:
        for r in _load_bundle(rf, "rules"):
            text = f"Rule {r['name']} — {r['description'].strip()} condition: {r['condition_dsl'].strip()}"
            e = _embed(text)
            q("""
                MATCH (w:Workspace {id: $ws})
                MERGE (rule:Rule {id: $id, workspace: $ws})
                SET rule.name = $name, rule.version = $version, rule.status = $status,
                    rule.tier = $tier, rule.effect = $effect, rule.priority = $priority,
                    rule.condition_dsl = $cond, rule.effect_args = $args,
                    rule.threshold_provenance = $prov,
                    rule.description = $desc,
                    rule.jurisdiction_scope = $jscope,
                    rule.operator_scope = $oscope,
                    rule.segment_scope = $sscope,
                    rule.shadow_until = $shadow_until,
                    rule.source_files = $src,
                    rule.created_at = $ts
                """ + (", rule.embedding = vecf32($emb)" if e else "") + """
                MERGE (w)-[:CONTAINS]->(rule)
                """, {
                    **W, "id": r["id"], "name": r["name"], "version": r["version"],
                    "status": r["status"], "tier": r["tier"], "effect": r["effect"],
                    "priority": r["priority"],
                    "cond": r["condition_dsl"].strip(),
                    "args": json.dumps(r.get("effect_args") or {}),
                    "prov": r["threshold_provenance"],
                    "desc": r["description"].strip(),
                    "jscope": r.get("jurisdiction_scope", []) or [],
                    "oscope": r.get("operator_scope", []) or [],
                    "sscope": r.get("segment_scope", []) or [],
                    "shadow_until": str(r.get("shadow_until") or ""),
                    "src": [str(rf.relative_to(ROOT))],
                    "ts": ts, **({"emb": e} if e else {}),
            })
            counts["rules"] += 1

            # Edges
            for path in (r.get("reads") or []):
                q("""
                    MATCH (rule:Rule {id: $rid, workspace: $ws})
                    MERGE (cr:ConceptRef {path: $p, workspace: $ws})
                    MERGE (rule)-[:READS]->(cr)
                """, {**W, "rid": r["id"], "p": path})
                counts["edges"] += 1
            for m in (r.get("mutates") or []):
                q("""
                    MATCH (rule:Rule {id: $rid, workspace: $ws})
                    MERGE (cr:ConceptRef {path: $p, workspace: $ws})
                    MERGE (rule)-[:MUTATES]->(cr)
                """, {**W, "rid": r["id"], "p": m})
                counts["edges"] += 1
            for code in (r.get("carries") or []):
                q("""
                    MATCH (rule:Rule {id: $rid, workspace: $ws})
                    MATCH (rc:ReasonCode {code: $c, workspace: $ws})
                    MERGE (rule)-[:CARRIES]->(rc)
                """, {**W, "rid": r["id"], "c": code})
                counts["edges"] += 1
            for jc in (r.get("jurisdiction_scope") or []):
                # MERGE (not MATCH) the Jurisdiction so unknown codes still
                # latch — pre-seeded ones already have name/regulator.
                q("""
                    MATCH (w:Workspace {id: $ws})
                    MATCH (rule:Rule {id: $rid, workspace: $ws})
                    MERGE (j:Jurisdiction {code: $c, workspace: $ws})
                    ON CREATE SET j.created_at = $ts
                    MERGE (w)-[:CONTAINS]->(j)
                    MERGE (rule)-[:GOVERNED_BY]->(j)
                """, {**W, "rid": r["id"], "c": jc, "ts": ts})
                counts["edges"] += 1
            for src in {r["threshold_provenance"], *(r.get("cites") or [])}:
                q("""
                    MATCH (rule:Rule {id: $rid, workspace: $ws})
                    MATCH (ref:Reference {source: $s, workspace: $ws})
                    MERGE (rule)-[:CITES]->(ref)
                """, {**W, "rid": r["id"], "s": src})
                counts["edges"] += 1

    # ── Spec requirements ──
    spec_doc = yaml.safe_load(
        (ROOT / "ontology/spec-requirements/_v1_spec_requirements.yaml").read_text()
    ) or {}
    for kind_key, kind in [("domains", "domain"), ("tables", "table"),
                            ("principles", "principle"), ("api_endpoints", "api_endpoint"),
                            ("event_topics", "event_topic"),
                            ("build_stages", "build_stage"),
                            ("open_decisions", "open_decision"),
                            # Newly covered spec sections (§1, §4, §5.1/5.3/5.4)
                            ("capabilities", "capability"),
                            ("plumbing", "plumbing"),
                            ("portability_mechanisms", "portability_mechanism")]:
        for entry in spec_doc.get(kind_key, []):
            text = f"Spec {kind} {entry.get('id')} {entry.get('name','')} {entry.get('summary','')}"
            e = _embed(text)
            q("""
                MATCH (w:Workspace {id: $ws})
                MERGE (s:SpecRequirement {id: $id, workspace: $ws})
                SET s.kind = $kind, s.name = $name,
                    s.spec_section = $sec, s.summary = $summary,
                    s.props_json = $props, s.created_at = $ts
                """ + (", s.embedding = vecf32($emb)" if e else "") + """
                MERGE (w)-[:CONTAINS]->(s)
                """, {
                    **W, "id": entry["id"], "kind": kind,
                    "name": entry.get("name") or entry.get("table_name") or entry.get("topic") or entry.get("path") or entry.get("question","")[:80],
                    "sec": entry.get("spec_section",""),
                    "summary": (entry.get("summary") or entry.get("description") or entry.get("emitted_when") or entry.get("question") or "")[:1000],
                    "props": json.dumps(entry, default=str),
                    "ts": ts,
                    **({"emb": e} if e else {}),
            })
            counts["spec_requirements"] += 1

    print(f"   {counts}")
    return counts


if __name__ == "__main__":
    from falkordb import FalkorDB
    g = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "localhost"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    ).select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))
    print(run(graph=g, workspace=os.getenv("VM_WORKSPACE", "responsible-technology")))
