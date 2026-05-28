"""FalkorDB :QAFinding writer + markdown report emitter (target-aware)."""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib

from vm.workflows.qa_framework.state import QAState

log = logging.getLogger("vm.workflows.qa_framework.persistence")


def persist_findings_to_falkordb(state: QAState) -> QAState:
    if state.get("error"):
        return {"falkordb_findings_written": 0}

    findings = state.get("findings") or []
    run_id = state.get("qa_run_id") or "unknown"
    target = state.get("target") or "?"

    try:
        from falkordb import FalkorDB
    except Exception as e:
        log.warning("falkordb not importable: %s", e)
        return {"falkordb_findings_written": 0}

    host = os.getenv("VM_FALKOR_HOST", "localhost")
    port = int(os.getenv("VM_FALKOR_PORT", "6379"))
    gname = os.getenv("VM_FALKOR_GRAPH", "vm")
    ws    = os.getenv("VM_WORKSPACE", "responsible-technology")

    try:
        db = FalkorDB(host=host, port=port)
        g = db.select_graph(gname)
    except Exception as e:
        log.warning("falkordb connect failed: %s", e)
        return {"falkordb_findings_written": 0}

    written = 0
    for f in findings:
        try:
            # :Workspace node uses {id: <name>}, not {name: <name>}.
            # MERGE on both keys so future workspaces with either shape work.
            g.query(
                """
                MERGE (ws:Workspace {id: $ws})
                CREATE (f:QAFinding {
                    qa_run_id: $rid,
                    target: $target,
                    node_name: $node,
                    check_kind: $kind,
                    verdict:    $verdict,
                    detail:     $detail,
                    evidence_json: $ev,
                    created_at: timestamp()
                })
                CREATE (ws)-[:HAS_FINDING]->(f)
                """,
                {
                    "ws": ws, "rid": run_id, "target": target,
                    "node": f.get("node_name"),
                    "kind": f.get("check_kind"),
                    "verdict": f.get("verdict"),
                    "detail": f.get("detail"),
                    "ev": json.dumps(f.get("evidence") or {}),
                },
            )
            written += 1
        except Exception as e:
            log.warning("falkordb finding write failed: %s", e)
            continue
    return {"falkordb_findings_written": written}


def emit_qa_report(state: QAState) -> QAState:
    if state.get("error"):
        return {}

    findings = state.get("findings") or []
    summary  = state.get("summary") or {}
    score    = state.get("fidelity_score")
    desc     = state.get("graph_descriptor") or {}
    plan_md  = state.get("refinement_plan_md") or "_no plan generated_"
    target   = state.get("target") or "?"
    run_id   = state.get("qa_run_id") or "?"

    ts = dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    fname = f"{target}_qa_{ts}.md"

    try_dirs = ["/app/docs/qa", "/tmp/vm_qa"]
    target_path: str | None = None
    for d in try_dirs:
        try:
            pathlib.Path(d).mkdir(parents=True, exist_ok=True)
            target_path = str(pathlib.Path(d) / fname)
            break
        except Exception:
            continue
    if target_path is None:
        return {"error": {"step": "emit_qa_report", "kind": "no_writable_dir",
                          "detail": str(try_dirs)}}

    score_pct = f"{score*100:.2f}%" if score is not None else "n/a"

    lines: list[str] = []
    lines.append(f"# {target.upper()} QA report — {ts}\n")
    lines.append(f"**Run id:** `{run_id}`\n")
    lines.append(f"**Fidelity:** {score_pct}  ·  "
                 f"pass {summary.get('pass', 0)}  ·  "
                 f"fail {summary.get('fail', 0)}  ·  "
                 f"unverifiable {summary.get('unverifiable', 0)}  ·  "
                 f"n/a {summary.get('not_applicable', 0)}\n")
    lines.append(f"**Graph:** {desc.get('node_count', 0)} nodes, "
                 f"{desc.get('edge_count', 0)} edges\n")
    lines.append("\n---\n\n## Findings\n")

    by_node: dict[str, list] = {}
    for f in findings:
        by_node.setdefault(f.get("node_name", "?"), []).append(f)
    for nn in sorted(by_node.keys()):
        lines.append(f"\n### `{nn}`\n")
        lines.append("| Check | Verdict | Detail |\n|---|---|---|\n")
        for f in by_node[nn]:
            v = f.get("verdict", "?")
            emoji = {"pass": "✅", "fail": "❌",
                     "unverifiable": "❓", "not_applicable": "—"}.get(v, "?")
            lines.append(f"| {f.get('check_kind')} | {emoji} {v} | {f.get('detail', '')} |\n")

    lines.append("\n---\n\n## Refinement plan\n\n")
    lines.append(plan_md)
    lines.append("\n")

    pathlib.Path(target_path).write_text("".join(lines), encoding="utf-8")
    log.info("emit_qa_report: wrote %s", target_path)
    return {"report_path": target_path}
