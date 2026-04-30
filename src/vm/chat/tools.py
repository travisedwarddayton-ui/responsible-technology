"""Tools the chat agent can call to query + simulate the rules engine.

Every tool returns a JSON-serialisable dict. The LLM picks one based on
the user's question, calls it, and gets back structured data it can
synthesise into a natural-language response.

Tools designed for testing/debugging the rules engine:

  list_personas             — enumerate the seeded demo personas
  get_facility              — current credit facility for a person
  recent_limit_events       — last N audit rows for a facility
  explain_decision          — backward-traverse a limit_event into ECOA notice
  simulate_authorise        — dry-run a drawdown without committing
  list_rules                — full rule catalogue grouped/filtered (the "what rules?" tool)
  search_rules              — keyword-match across rules
  get_rule                  — full :Rule + edges (READS/CARRIES/CITES/GOVERNED_BY)
  shadow_report             — counts + distribution for a rule in shadow
  verify_audit_chain        — re-walk audit.event_log; report tampering
"""

from __future__ import annotations

import json
import os
from typing import Any
from uuid import UUID

from falkordb import FalkorDB

from vm.audit import verify_chain
from vm.db import cursor
from vm.evaluator import Evaluator
from vm.evaluator.loader import load_rules
from vm.features.cache import FeatureCache
from vm.shadow import shadow_report as _shadow_report

WORKSPACE = os.getenv("VM_WORKSPACE", "responsible-technology")


def _falkor():
    db = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "localhost"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    )
    return db.select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))


def _rows(res) -> list[dict]:
    cols = res.header
    return [
        {c[1] if isinstance(c, (list, tuple)) else c: row[i] for i, c in enumerate(cols)}
        for row in res.result_set
    ]


# ─── Tools ──────────────────────────────────────────────────────────────

def list_personas() -> dict:
    """Enumerate every seeded demo persona with their facility status."""
    from vm.compliance import with_purpose
    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        cur.execute("""
            SELECT p.person_id, p.legal_first_name AS name,
                   p.kyc_status, p.kyc_expires_at,
                   f.facility_id, f.current_limit, f.utilisation_pct,
                   f.affordability_score, f.status AS facility_status
            FROM identity.person p
            LEFT JOIN credit.facility f ON f.person_id = p.person_id
            WHERE p.legal_last_name = 'Demo'
            ORDER BY p.legal_first_name
        """)
        rows = [dict(r) for r in cur]
    return {"personas": rows, "count": len(rows)}


def get_facility(person_name_or_id: str) -> dict:
    """Get the current credit facility for a persona by name (alice/bob/...) or UUID."""
    from vm.compliance import with_purpose
    pname = person_name_or_id.lower()
    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        cur.execute("""
            SELECT p.person_id, p.legal_first_name AS name,
                   p.kyc_status, p.kyc_tier, p.kyc_expires_at,
                   p.pep_flag, p.sanctions_flag, p.self_excluded_until,
                   f.*
            FROM identity.person p
            LEFT JOIN credit.facility f ON f.person_id = p.person_id
            WHERE lower(p.legal_first_name) = %s OR p.person_id::text = %s
            LIMIT 1
        """, (pname, person_name_or_id))
        row = cur.fetchone()
    if not row:
        return {"error": f"no person found matching {person_name_or_id!r}"}
    return {"person": dict(row)}


def recent_limit_events(person_name_or_id: str, n: int = 10) -> dict:
    """Last N entries from credit.limit_event for this person's facility."""
    fac = get_facility(person_name_or_id).get("person", {})
    if "facility_id" not in fac:
        return {"error": f"no facility for {person_name_or_id!r}"}
    with cursor() as cur:
        cur.execute("""
            SELECT event_id, change_type, previous_limit, new_limit, delta,
                   trigger_source, rule_id, reason_code, reason_narrative,
                   feature_snapshot, created_at
            FROM credit.limit_event
            WHERE facility_id = %s
            ORDER BY created_at DESC LIMIT %s
        """, (str(fac["facility_id"]), n))
        events = [dict(r) for r in cur]
    return {"facility_id": str(fac["facility_id"]), "events": events,
            "count": len(events)}


def explain_decision(limit_event_id: str) -> dict:
    """Backward-traverse a credit.limit_event into a full ECOA Reg B notice.

    Walks: limit_event → :Rule → :ReasonCode → :Reference (citation chain).
    Returns the assembled notice text + the raw graph nodes for inspection.
    """
    with cursor() as cur:
        cur.execute(
            "SELECT * FROM credit.limit_event WHERE event_id = %s",
            (limit_event_id,),
        )
        evt = cur.fetchone()
    if not evt:
        return {"error": f"limit_event {limit_event_id!r} not found"}

    g = _falkor()
    rule_id = evt["rule_id"]
    rule_walk = _rows(g.query("""
        MATCH (r:Rule {id: $rid, workspace: $ws})
        OPTIONAL MATCH (r)-[:CARRIES]->(rc:ReasonCode)
        OPTIONAL MATCH (r)-[:CITES]->(ref:Reference)
        OPTIONAL MATCH (r)-[:GOVERNED_BY]->(j:Jurisdiction)
        RETURN r.name AS rule_name, r.description AS rule_description,
               r.condition_dsl AS condition,
               r.threshold_provenance AS provenance,
               collect(DISTINCT rc.code) AS reason_codes,
               collect(DISTINCT rc.description) AS notice_texts,
               collect(DISTINCT ref.source) AS citations,
               collect(DISTINCT ref.title) AS citation_titles,
               collect(DISTINCT j.code) AS jurisdictions
    """, {"rid": rule_id, "ws": WORKSPACE}))

    walk = rule_walk[0] if rule_walk else {}
    notice_text = (walk.get("notice_texts") or [""])[0]
    return {
        "limit_event": dict(evt),
        "rule": {
            "id": rule_id,
            "name": walk.get("rule_name"),
            "description": walk.get("rule_description"),
            "condition": walk.get("condition"),
            "threshold_provenance": walk.get("provenance"),
        },
        "reason_codes":   walk.get("reason_codes", []),
        "citations":      walk.get("citations", []),
        "citation_titles": walk.get("citation_titles", []),
        "jurisdictions":  walk.get("jurisdictions", []),
        "ecoa_notice": (
            f"Adverse Action Notice (12 CFR §1002.9):\n\n"
            f"Action: {evt['change_type'].upper()} (limit {evt['previous_limit']} → {evt['new_limit']})\n"
            f"Effective: {evt['effective_at']}\n"
            f"Principal reason: {notice_text}\n"
            f"Authority: {(walk.get('citations') or [''])[0]}"
        ),
    }


def simulate_authorise(person_name_or_id: str, amount: float) -> dict:
    """Dry-run an authorise request without committing anything.

    Loads rules, builds context exactly as the real evaluator would, runs
    eval, returns the would-be decision + every rule that would have fired
    + the feature snapshot.
    """
    fac = get_facility(person_name_or_id).get("person", {})
    if "facility_id" not in fac:
        return {"error": f"no facility for {person_name_or_id!r}"}

    rules = load_rules(statuses=("active", "shadow"))
    ev = Evaluator(rules=rules, features=FeatureCache())
    decision = ev.decide(
        person_id=str(fac["person_id"]),
        facility={k: fac.get(k) for k in
                  ("current_limit", "outstanding_balance", "utilisation_pct",
                   "affordability_score", "status")},
        event_ctx={"drawdown": {"amount": float(amount)}},
        jurisdiction="US-NJ",
    )
    return {
        "would_decide":  "DECLINE" if (decision.winning and decision.winning.effect
                                       in ("block_drawdown", "freeze", "revoke"))
                          else "AUTHORISE_WITH_REASON" if decision.winning
                          else "AUTHORISE",
        "winning_rule":  decision.winning.__dict__ if decision.winning else None,
        "all_firings":   [f.__dict__ for f in decision.contributing],
        "shadow_firings": [f.__dict__ for f in decision.shadow],
        "feature_snapshot": decision.feature_snapshot,
    }


_GROUP_KEYS = {
    "tier", "effect", "status", "provenance", "jurisdiction", "category",
}


def _category_for(rule: dict) -> str:
    """Heuristic bucket for a rule based on its primary citation + effect."""
    prov = (rule.get("provenance") or "").lower()
    cites = " ".join(rule.get("cites") or []).lower()
    name  = (rule.get("name") or "").lower()
    blob  = f"{prov} {cites} {name}"
    if "kyc" in blob or "sanctions" in blob or "ofac" in blob:    return "Identity / KYC / sanctions"
    if "sar" in blob or "aml" in blob or "structur" in blob:      return "AML / structuring / SAR"
    if "self_exclu" in blob or "self-exclu" in blob or "rg_" in blob \
       or "nice_ng248" in blob or "responsible" in blob:          return "Responsible gambling / self-exclusion"
    if "loss" in blob or "chase" in blob or "deposit_after" in blob: return "Loss-chase / deposit-after-loss"
    if "velocity" in blob or "burst" in blob or "frequen" in blob: return "Velocity / play-frequency"
    if "afford" in blob or "income" in blob:                      return "Affordability / income"
    if "pep" in blob:                                             return "PEP screening"
    return "Other / behavioural"


def list_rules(group_by: str = "category",
               status: str | None = None,
               tier: str | None = None,
               jurisdiction: str | None = None,
               include_details: bool = False,
               include_dsl: bool = False,
               limit: int = 50) -> dict:
    """Catalogue snapshot of all loaded rules.

    By default returns only aggregate counts + per-group rule IDs/names —
    NOT descriptions, NOT provenance, NOT DSL. This stays well under the
    LLM context window even with thousands of rules. To inspect specific
    rules, follow up with get_rule(rule_id) or search_rules(query).

    Args:
      group_by:    {category, tier, effect, status, provenance, jurisdiction}
      status:      optional filter — "active" | "shadow" | "draft"
      tier:        optional filter — "1" | "2" | "3"
      jurisdiction: optional filter — "US-NJ" | "US-FED" | etc. (substring match)
      include_details: include description + provenance + cites per rule (default false)
      include_dsl: include raw condition_dsl per rule (default false)
      limit:       max rules per group when include_details=true (default 50)
    """
    if group_by not in _GROUP_KEYS:
        group_by = "category"

    g = _falkor()
    where = ["r.workspace = $ws"]
    params: dict = {"ws": WORKSPACE}
    if status:
        where.append("toLower(r.status) = $status"); params["status"] = status.lower()
    if tier:
        where.append("toString(r.tier) = $tier");    params["tier"]   = str(tier)
    if jurisdiction:
        where.append("ANY(j IN r.jurisdiction_scope WHERE toLower(j) CONTAINS $juris)")
        params["juris"] = jurisdiction.lower()

    # Always fetch the lightweight fields needed for grouping + counting.
    fields = (
        "r.id AS id, r.name AS name, r.tier AS tier, r.effect AS effect, "
        "r.priority AS priority, r.status AS status, "
        "r.threshold_provenance AS provenance, "
        "r.jurisdiction_scope AS jurisdiction"
    )
    if include_details:
        fields += ", r.description AS description"
    if include_dsl:
        fields += ", r.condition_dsl AS condition_dsl"

    rows = _rows(g.query(
        f"MATCH (r:Rule) WHERE {' AND '.join(where)} "
        f"RETURN {fields} "
        f"ORDER BY r.tier ASC, r.priority DESC, r.id ASC",
        params,
    ))

    # Group
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if group_by == "jurisdiction":
            # jurisdiction_scope is a list — fan out one entry per jurisdiction
            for j in (r.get("jurisdiction") or ["—"]):
                groups.setdefault(str(j), []).append(r)
        else:
            key = _category_for(r) if group_by == "category" else (r.get(group_by) or "—")
            groups.setdefault(str(key), []).append(r)

    def _count(field):
        out: dict = {}
        for r in rows:
            v = r.get(field) or "—"
            if isinstance(v, list):
                for x in (v or ["—"]):
                    out[str(x)] = out.get(str(x), 0) + 1
            else:
                out[str(v)] = out.get(str(v), 0) + 1
        return out

    # SUMMARY mode (default): per-group return only id+name list to keep
    # response under ~10 KB even with 1500+ rules. Caller can drill in via
    # get_rule(id) or search_rules(query).
    summary_groups = {}
    for k in sorted(groups):
        items = groups[k]
        if include_details:
            summary_groups[k] = items[:limit]
            if len(items) > limit:
                summary_groups[k].append({"_truncated": len(items) - limit})
        else:
            summary_groups[k] = {
                "count": len(items),
                "rule_ids": [r["id"] for r in items[:limit]],
                "truncated": max(0, len(items) - limit),
            }

    return {
        "total":   len(rows),
        "filter":  {"status": status, "tier": tier, "jurisdiction": jurisdiction},
        "group_by": group_by,
        "summary_only": not include_details,
        "groups":  summary_groups,
        "counts": {
            "by_status":       _count("status"),
            "by_tier":         _count("tier"),
            "by_effect":       _count("effect"),
            "by_jurisdiction": _count("jurisdiction"),
        },
    }


def search_rules(query: str, limit: int = 10) -> dict:
    """Case-insensitive keyword search across rule name + description + DSL.
    Uses CONTAINS (FalkorDB has no =~ regex operator)."""
    g = _falkor()
    needle = (query or "").lower()
    if not needle:
        return {"query": query, "results": [], "count": 0}
    rows = _rows(g.query(f"""
        MATCH (r:Rule) WHERE r.workspace = $ws
        AND (toLower(r.name)          CONTAINS $needle
          OR toLower(r.description)   CONTAINS $needle
          OR toLower(r.condition_dsl) CONTAINS $needle)
        RETURN r.id AS id, r.name AS name, r.tier AS tier, r.effect AS effect,
               r.priority AS priority, r.status AS status,
               r.threshold_provenance AS provenance, r.description AS description
        ORDER BY r.priority DESC LIMIT {int(limit)}
    """, {"ws": WORKSPACE, "needle": needle}))
    return {"query": query, "results": rows, "count": len(rows)}


def get_rule(rule_id: str) -> dict:
    """Full :Rule node + every edge (READS, MUTATES, CARRIES, CITES, GOVERNED_BY)."""
    g = _falkor()
    base = _rows(g.query("""
        MATCH (r:Rule {id: $id, workspace: $ws})
        RETURN r.id AS id, r.name AS name, r.tier AS tier, r.effect AS effect,
               r.priority AS priority, r.status AS status, r.version AS version,
               r.condition_dsl AS condition_dsl, r.effect_args AS effect_args,
               r.threshold_provenance AS provenance, r.description AS description,
               r.shadow_until AS shadow_until,
               r.jurisdiction_scope AS jurisdiction_scope
    """, {"id": rule_id, "ws": WORKSPACE}))
    if not base:
        return {"error": f"rule {rule_id!r} not found"}
    rule = base[0]

    def edges(rel: str):
        rows = _rows(g.query(
            f"MATCH (r:Rule {{id: $id, workspace: $ws}})-[:{rel}]->(x) "
            f"RETURN coalesce(x.code, x.path, x.name, x.source, x.title) AS t",
            {"id": rule_id, "ws": WORKSPACE},
        ))
        return [r["t"] for r in rows if r.get("t")]

    rule["reads"]       = edges("READS")
    rule["mutates"]     = edges("MUTATES")
    rule["carries"]     = edges("CARRIES")
    rule["cites"]       = edges("CITES")
    rule["governed_by"] = edges("GOVERNED_BY")
    return {"rule": rule}


def shadow_report(rule_id: str) -> dict:
    """How many times has a shadow rule would-have-fired? Distribution + samples."""
    rep = _shadow_report(rule_id)
    return {"report": rep.__dict__}


def verify_audit_chain() -> dict:
    """Re-walk audit.event_log, report tampering. Should always return ok=True."""
    ok, breaks = verify_chain()
    return {"chain_intact": ok, "break_count": len(breaks),
            "breaks": breaks[:10]}


# ─── Tool registry (LLM-facing schema) ───────────────────────────────────

TOOLS: dict[str, dict[str, Any]] = {
    "list_personas": {
        "fn": list_personas,
        "schema": {
            "type": "function",
            "function": {
                "name": "list_personas",
                "description": "List the demo personas (Alice, Bob, Carol, David, Erin) with their current facility status.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
    },
    "get_facility": {
        "fn": get_facility,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_facility",
                "description": "Look up the credit facility + KYC status for one person by name (alice/bob/carol/david/erin) or UUID.",
                "parameters": {"type": "object",
                    "properties": {"person_name_or_id": {"type": "string"}},
                    "required": ["person_name_or_id"]},
            },
        },
    },
    "recent_limit_events": {
        "fn": recent_limit_events,
        "schema": {
            "type": "function",
            "function": {
                "name": "recent_limit_events",
                "description": "Get the last N rows of credit.limit_event for a person's facility. Use this to see what rules have fired.",
                "parameters": {"type": "object",
                    "properties": {
                        "person_name_or_id": {"type": "string"},
                        "n": {"type": "integer", "default": 10}},
                    "required": ["person_name_or_id"]},
            },
        },
    },
    "explain_decision": {
        "fn": explain_decision,
        "schema": {
            "type": "function",
            "function": {
                "name": "explain_decision",
                "description": "Walk a limit_event backward through the rules graph to produce an ECOA Reg B adverse-action notice citing rule + reason + authority. The killer demo of the patent's auditability claim.",
                "parameters": {"type": "object",
                    "properties": {"limit_event_id": {"type": "string", "description": "UUID of the credit.limit_event row"}},
                    "required": ["limit_event_id"]},
            },
        },
    },
    "simulate_authorise": {
        "fn": simulate_authorise,
        "schema": {
            "type": "function",
            "function": {
                "name": "simulate_authorise",
                "description": "Dry-run an authorise request for a person + amount. Shows what would happen WITHOUT committing. Returns the winning rule, all firings, the shadow firings, and the feature snapshot.",
                "parameters": {"type": "object",
                    "properties": {
                        "person_name_or_id": {"type": "string"},
                        "amount": {"type": "number"}},
                    "required": ["person_name_or_id", "amount"]},
            },
        },
    },
    "list_rules": {
        "fn": list_rules,
        "schema": {
            "type": "function",
            "function": {
                "name": "list_rules",
                "description": (
                    "Catalogue snapshot of all loaded rules. By default returns "
                    "ONLY counts + per-group rule IDs (no descriptions). Use this "
                    "for inventory questions like 'what rules do you have', "
                    "'what jurisdictions are covered', 'how many AML rules', "
                    "'what's in shadow vs active'. To inspect a specific rule, "
                    "follow up with get_rule(id). To find rules by topic, "
                    "use search_rules(query) instead. Set include_details=true "
                    "ONLY when the user asks for full descriptions of a narrow "
                    "filtered subset (combine with status / tier / jurisdiction)."
                ),
                "parameters": {"type": "object",
                    "properties": {
                        "group_by": {"type": "string",
                                     "enum": ["category", "tier", "effect", "status",
                                              "provenance", "jurisdiction"],
                                     "default": "category",
                                     "description": "Axis to bucket rules along. Use 'jurisdiction' to answer 'where are you compliant'."},
                        "status":   {"type": "string", "enum": ["active", "shadow", "draft"],
                                     "description": "Optional: only rules in this lifecycle status."},
                        "tier":     {"type": "string", "enum": ["1", "2", "3"],
                                     "description": "Optional: only rules at this evaluator tier."},
                        "jurisdiction": {"type": "string",
                                         "description": "Optional substring filter on jurisdiction_scope (e.g. 'US-NJ', 'US-FED')."},
                        "include_details": {"type": "boolean", "default": False,
                                            "description": "If true, include description + provenance per rule. ONLY use after narrowing with filters; will be capped by `limit`."},
                        "include_dsl": {"type": "boolean", "default": False,
                                        "description": "If true and include_details is true, also include raw condition DSL per rule."},
                        "limit":    {"type": "integer", "default": 50,
                                     "description": "Max rules per group when include_details=true."}},
                    "required": []},
            },
        },
    },
    "search_rules": {
        "fn": search_rules,
        "schema": {
            "type": "function",
            "function": {
                "name": "search_rules",
                "description": "Keyword-search across rule name + description + DSL. Use this to find rules by topic (e.g. 'deposit', 'kyc', 'self-exclusion').",
                "parameters": {"type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer", "default": 10}},
                    "required": ["query"]},
            },
        },
    },
    "get_rule": {
        "fn": get_rule,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_rule",
                "description": "Full details of one rule by ID (e.g. R023). Returns the condition DSL, effect, threshold provenance, and every typed edge (READS, CARRIES, CITES, GOVERNED_BY).",
                "parameters": {"type": "object",
                    "properties": {"rule_id": {"type": "string"}},
                    "required": ["rule_id"]},
            },
        },
    },
    "shadow_report": {
        "fn": shadow_report,
        "schema": {
            "type": "function",
            "function": {
                "name": "shadow_report",
                "description": "Shadow-mode firing counts + effect distribution + sample facilities for a rule still in shadow status.",
                "parameters": {"type": "object",
                    "properties": {"rule_id": {"type": "string"}},
                    "required": ["rule_id"]},
            },
        },
    },
    "verify_audit_chain": {
        "fn": verify_audit_chain,
        "schema": {
            "type": "function",
            "function": {
                "name": "verify_audit_chain",
                "description": "Re-walk the entire audit.event_log SHA-256 hash chain and report any tampering. Should always return chain_intact=true.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
    },
}


def all_schemas() -> list[dict]:
    return [t["schema"] for t in TOOLS.values()]


def call(name: str, args: dict) -> dict:
    if name not in TOOLS:
        return {"error": f"unknown tool {name!r}"}
    try:
        return TOOLS[name]["fn"](**(args or {}))
    except Exception as e:
        return {"error": str(e), "tool": name, "args": args}
