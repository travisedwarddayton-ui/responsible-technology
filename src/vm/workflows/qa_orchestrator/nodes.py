"""QA Orchestrator nodes.

    load_all_findings         — Cypher over FalkorDB :QAFinding nodes
    pick_latest_per_target    — collapse multiple runs to most-recent per target
    rank_findings             — severity scoring + P0-P3 buckets
    group_findings            — by target × by node × by check_kind
    synthesise_priority_plan  — LLM-grounded plan over the top-N
    emit_priority_report      — markdown out to /app/docs/qa/
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib
from typing import Any

from vm.workflows.qa_orchestrator.state import (
    QAOrchestratorState,
    RankedFinding,
)

log = logging.getLogger("vm.workflows.qa_orchestrator")


# ─── Severity model ──────────────────────────────────────────────────────
# Score = base (verdict) + boost (check_kind risk) + recency_decay
# Buckets: P0 (≥80) · P1 (60-79) · P2 (40-59) · P3 (<40)
#
# Verdict bases:
#   fail          → 60   (real assertion failure)
#   unverifiable  → 20   (resolver gap, not a bug per se)
#   not_applicable→ 0
#   pass          → 0    (we don't rank passes)
#
# Check-kind risk boosts (added to the base when the kind matters more):
#   db_dependency       +25  schema drift → production crash
#   audit_emission      +20  patent auditability claim broken
#   state_contract      +15  hallucination class
#   failure_mode        +10  silent skip risk
#   idempotency         +10  duplicate-write risk
#   concurrency         +10  race-condition risk
#   code_callable       +5   dev-time noise; usually a refactor delta

_VERDICT_BASE = {
    "fail": 60,
    "unverifiable": 20,
    "not_applicable": 0,
    "pass": 0,
}

_KIND_BOOST = {
    "db_dependency":   25,
    "audit_emission":  20,
    "state_contract":  15,
    "failure_mode":    10,
    "idempotency":     10,
    "concurrency":     10,
    "code_callable":    5,
}


def _severity_score(verdict: str, check_kind: str) -> tuple[int, str]:
    base = _VERDICT_BASE.get(verdict, 0)
    boost = _KIND_BOOST.get(check_kind, 0)
    score = min(100, base + boost)
    if score >= 80:
        bucket = "P0"
    elif score >= 60:
        bucket = "P1"
    elif score >= 40:
        bucket = "P2"
    else:
        bucket = "P3"
    return score, bucket


# ─── Discovery ───────────────────────────────────────────────────────────


def load_all_findings(state: QAOrchestratorState) -> QAOrchestratorState:
    """Pull every :QAFinding from FalkorDB. Optionally restrict to a
    target list and/or to the latest qa_run_id per target."""
    try:
        from falkordb import FalkorDB
    except Exception as e:
        return {"error": {"step": "load_all_findings", "kind": "falkordb_import",
                          "detail": str(e)}}

    host = os.getenv("VM_FALKOR_HOST", "localhost")
    port = int(os.getenv("VM_FALKOR_PORT", "6379"))
    gname = os.getenv("VM_FALKOR_GRAPH", "vm")

    try:
        db = FalkorDB(host=host, port=port)
        g = db.select_graph(gname)
    except Exception as e:
        return {"error": {"step": "load_all_findings", "kind": "falkordb_connect",
                          "detail": str(e)}}

    where_clause = ""
    params: dict[str, Any] = {}
    if state.get("targets_filter"):
        where_clause = "WHERE f.target IN $targets"
        params["targets"] = state["targets_filter"]

    try:
        res = g.query(
            f"""
            MATCH (f:QAFinding)
            {where_clause}
            RETURN f.target AS target, f.qa_run_id AS qa_run_id,
                   f.node_name AS node_name, f.check_kind AS check_kind,
                   f.verdict AS verdict, f.detail AS detail,
                   f.evidence_json AS evidence_json,
                   f.created_at AS created_at
            ORDER BY f.created_at DESC
            """,
            params,
        )
    except Exception as e:
        log.exception("load_all_findings query failed")
        return {"error": {"step": "load_all_findings", "kind": "cypher_error",
                          "detail": str(e)}}

    raw: list[dict[str, Any]] = []
    for row in (res.result_set or []):
        # FalkorDB returns columns in the order of the RETURN clause
        target, qa_run_id, node_name, check_kind, verdict, detail, ev_json, created_at = row
        try:
            evidence = json.loads(ev_json) if ev_json else {}
        except Exception:
            evidence = {}
        raw.append({
            "target":     target,
            "qa_run_id":  qa_run_id,
            "node_name":  node_name,
            "check_kind": check_kind,
            "verdict":    verdict,
            "detail":     detail,
            "evidence":   evidence,
            "created_at": created_at,
        })

    return {"raw_findings": raw}


def pick_latest_per_target(state: QAOrchestratorState) -> QAOrchestratorState:
    """Collapse to the most-recent qa_run_id per target unless the caller
    asked for the union over time."""
    if state.get("error"):
        return {}
    raw = state.get("raw_findings") or []
    if not state.get("only_latest_per_target", True):
        return {"target_run_index": {}}

    # Cypher already ORDER BY created_at DESC, so the first run_id we see
    # per target is the latest.
    latest: dict[str, str] = {}
    for r in raw:
        t = r["target"]
        if t not in latest:
            latest[t] = r["qa_run_id"]
    filtered = [r for r in raw if latest.get(r["target"]) == r["qa_run_id"]]
    return {"raw_findings": filtered, "target_run_index": latest}


# ─── Ranking ─────────────────────────────────────────────────────────────


def rank_findings(state: QAOrchestratorState) -> QAOrchestratorState:
    if state.get("error"):
        return {}
    raw = state.get("raw_findings") or []
    ranked: list[RankedFinding] = []
    for r in raw:
        verdict = r.get("verdict") or ""
        if verdict in ("pass", "not_applicable"):
            # Don't surface passes / NAs in the priority plan
            continue
        score, bucket = _severity_score(verdict, r.get("check_kind") or "")
        ranked.append({
            "target":     r["target"],
            "qa_run_id":  r["qa_run_id"],
            "node_name":  r["node_name"],
            "check_kind": r["check_kind"],
            "verdict":    verdict,
            "detail":     r.get("detail") or "",
            "evidence":   r.get("evidence") or {},
            "severity":   bucket,
            "severity_score": score,
        })
    ranked.sort(key=lambda f: f["severity_score"], reverse=True)

    dist = {"P0": 0, "P1": 0, "P2": 0, "P3": 0}
    for f in ranked:
        dist[f["severity"]] = dist.get(f["severity"], 0) + 1

    return {"ranked_findings": ranked, "severity_distribution": dist}


# ─── Grouping ────────────────────────────────────────────────────────────


def group_findings(state: QAOrchestratorState) -> QAOrchestratorState:
    if state.get("error"):
        return {}
    ranked = state.get("ranked_findings") or []

    by_target: dict[str, list[RankedFinding]] = {}
    by_node:   dict[str, list[RankedFinding]] = {}
    by_kind:   dict[str, list[RankedFinding]] = {}
    for f in ranked:
        by_target.setdefault(f["target"], []).append(f)
        by_node.setdefault(f"{f['target']}::{f['node_name']}", []).append(f)
        by_kind.setdefault(f["check_kind"], []).append(f)

    return {
        "findings_by_target": by_target,
        "findings_by_node":   by_node,
        "findings_by_kind":   by_kind,
    }


# ─── LLM-grounded synthesis ──────────────────────────────────────────────


def synthesise_priority_plan(state: QAOrchestratorState) -> QAOrchestratorState:
    if state.get("error"):
        return {}

    from openai import OpenAI
    base_url = os.getenv("VM_LLM_BASE_URL", "http://localhost:11434/v1")
    model    = os.getenv("VM_LLM_MODEL",    "qwen2.5:7b-instruct")
    api_key  = os.getenv("VM_LLM_API_KEY",  "not-needed-for-local")
    client = OpenAI(base_url=base_url, api_key=api_key, timeout=90.0, max_retries=0)

    ranked = state.get("ranked_findings") or []
    dist   = state.get("severity_distribution") or {}
    targets = list((state.get("findings_by_target") or {}).keys())
    top_p0_p1 = [f for f in ranked if f["severity"] in ("P0", "P1")][:30]

    system = """You are the QA Orchestrator for Virtual Marker.

You receive ranked QA findings across multiple workflow targets
(phase_a, phase_b, phase_b_prelude, phase_c, phase_d, ...).

Produce a markdown priority plan:
  - Start with a one-paragraph executive summary citing the
    severity distribution and target coverage.
  - Group recommendations by severity (P0 first), then by target.
  - For each P0/P1 finding, recommend a SPECIFIC fix and cite the
    (target, node_name, check_kind) triple.
  - End with a "next sprint" section listing the top 5 items in
    execution order.

Never invent findings. Never restate passes.
"""

    user = f"""Severity distribution: {json.dumps(dist)}
Targets in scope: {targets}

Top P0/P1 findings ({len(top_p0_p1)} of {len(ranked)} ranked):
```json
{json.dumps(top_p0_p1, indent=2, default=str)[:10000]}
```

Produce the priority plan now."""

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            temperature=0.0,
            max_tokens=2400,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        plan = resp.choices[0].message.content or "(LLM returned empty)"
    except Exception as e:
        plan = f"# Priority plan\n\n_LLM synthesis failed: {e}_\n"

    return {"priority_plan_md": plan}


# ─── Report emit ─────────────────────────────────────────────────────────


def emit_priority_report(state: QAOrchestratorState) -> QAOrchestratorState:
    if state.get("error"):
        return {}

    ts = dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    rid = state.get("orchestrator_run_id") or "?"
    fname = f"qa_orchestrator_{ts}.md"

    target_path: str | None = None
    for d in ["/app/docs/qa", "/tmp/vm_qa"]:
        try:
            pathlib.Path(d).mkdir(parents=True, exist_ok=True)
            target_path = str(pathlib.Path(d) / fname)
            break
        except Exception:
            continue
    if target_path is None:
        return {"error": {"step": "emit_priority_report",
                          "kind": "no_writable_dir", "detail": ""}}

    ranked = state.get("ranked_findings") or []
    dist   = state.get("severity_distribution") or {}
    targets = list((state.get("findings_by_target") or {}).keys())
    target_runs = state.get("target_run_index") or {}

    lines: list[str] = []
    lines.append(f"# QA Orchestrator report — {ts}\n")
    lines.append(f"**Orchestrator run id:** `{rid}`\n")
    lines.append(f"**Severity distribution:** "
                 f"P0={dist.get('P0', 0)}  ·  "
                 f"P1={dist.get('P1', 0)}  ·  "
                 f"P2={dist.get('P2', 0)}  ·  "
                 f"P3={dist.get('P3', 0)}  ·  "
                 f"total {len(ranked)}\n")
    lines.append(f"**Targets in scope:** {', '.join(targets) or '(none)'}\n")
    lines.append("\n**Latest QA run per target:**\n")
    for t, rid_ in sorted(target_runs.items()):
        lines.append(f"  - `{t}` → `{rid_}`\n")

    lines.append("\n---\n\n## Ranked findings (top 50)\n\n")
    lines.append("| Severity | Target | Node | Check | Detail |\n")
    lines.append("|---|---|---|---|---|\n")
    for f in ranked[:50]:
        lines.append(f"| {f['severity']} ({f['severity_score']}) | "
                     f"`{f['target']}` | `{f['node_name']}` | "
                     f"{f['check_kind']} | {f['detail']} |\n")

    lines.append("\n---\n\n## LLM-synthesised priority plan\n\n")
    lines.append(state.get("priority_plan_md") or "_no plan generated_")
    lines.append("\n")

    pathlib.Path(target_path).write_text("".join(lines), encoding="utf-8")
    return {"report_path": target_path}
