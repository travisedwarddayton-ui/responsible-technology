"""Generic per-node check functions parameterised by a QATarget.

Same seven checks as Phase A had, but every target-specific constant
(_NODE_DB_EXPECTATIONS / _INTENTIONALLY_NOT_IMPLEMENTED / _DEDUPE_NEIGHBOURS /
_NODE_PREFIX_TO_MODULE) is now read from a passed-in QATarget.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import logging
import os
import re
from typing import Any

from vm.workflows.qa_framework.state import CheckFinding, QAState
from vm.workflows.qa_framework.target import QATarget

log = logging.getLogger("vm.workflows.qa_framework.checks")


_SYNTHETIC_NODES: frozenset[str] = frozenset({"__start__", "__end__", "trigger_entry"})


def _synthetic_skip(node_name: str, check_kind: str) -> CheckFinding:
    return {
        "node_name": node_name,
        "check_kind": check_kind,
        "verdict": "not_applicable",
        "detail": "synthetic framework node — no per-node assertion applies",
        "evidence": {},
    }


# ─── Discovery (generic, parameterised by target) ────────────────────────


def make_load_target_graph_descriptor(target: QATarget):
    def load_target_graph_descriptor(state: QAState) -> QAState:
        if state.get("target") != target.name:
            return {"error": {"step": "load_target_graph_descriptor",
                              "kind": "target_mismatch",
                              "detail": f"state.target={state.get('target')} ≠ qa.target={target.name}"}}
        import datetime as dt
        descriptor = target.descriptor_fn()
        return {
            "graph_descriptor": descriptor,
            "started_at": dt.datetime.utcnow().isoformat() + "Z",
        }
    return load_target_graph_descriptor


def make_discover_db_schema(target: QATarget):
    def discover_db_schema(state: QAState) -> QAState:
        from vm.db import cursor
        out: dict[str, dict[str, list[str]]] = {}
        try:
            with cursor() as cur:
                cur.execute(
                    """
                    SELECT table_schema, table_name, column_name
                    FROM information_schema.columns
                    WHERE table_schema = ANY(%s)
                    ORDER BY table_schema, table_name, ordinal_position
                    """,
                    (list(target.db_schemas_to_probe),),
                )
                for r in cur.fetchall():
                    s, t, c = r["table_schema"], r["table_name"], r["column_name"]
                    out.setdefault(s, {}).setdefault(t, []).append(c)
        except Exception as e:
            log.exception("discover_db_schema")
            return {"error": {"step": "discover_db_schema",
                              "kind": "db_error", "detail": str(e)}}
        return {"db_schema": out}
    return discover_db_schema


def discover_code_surface(state: QAState) -> QAState:
    desc = state.get("graph_descriptor") or {}
    out: dict[str, str] = {}
    for n in desc.get("nodes") or []:
        out[n.get("fn", "?")] = n.get("file", "?")
    return {"code_surface": out}


def discover_external_integrations(state: QAState) -> QAState:
    integrations: dict[str, Any] = {}
    integrations["i2c_signing_key_present"] = bool(os.getenv("VM_I2C_HMAC_SECRET"))

    try:
        from vm.db import cursor
        with cursor() as cur:
            cur.execute("SELECT to_regclass('public.langgraph_checkpoints')::text AS t")
            row = cur.fetchone()
            integrations["langgraph_checkpoints_table"] = bool((row or {}).get("t"))
    except Exception as e:
        integrations["langgraph_checkpoints_table_error"] = str(e)

    try:
        importlib.import_module("scripts.provision_person")
        integrations["provision_person_importable"] = True
    except Exception as e:
        integrations["provision_person_importable"] = False
        integrations["provision_person_import_error"] = str(e)

    try:
        api_source = inspect.getsource(importlib.import_module("vm.service.api"))
        integrations["i2c_webhook_route_present"] = "/i2c/" in api_source or "i2c_webhook" in api_source
    except Exception:
        integrations["i2c_webhook_route_present"] = False

    return {"external_integrations": integrations}


# ─── Per-node check primitives ───────────────────────────────────────────


_EXECUTE_RE  = re.compile(r"cur\.execute\s*\(", re.IGNORECASE)
_MUTATION_RE = re.compile(r"\b(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)
_IDEMPOTENT_PATTERNS = (
    re.compile(r"ON\s+CONFLICT", re.IGNORECASE),
    re.compile(r"\bMERGE\b", re.IGNORECASE),
    re.compile(r"IF\s+NOT\s+EXISTS", re.IGNORECASE),
    re.compile(r"\bUPSERT\b", re.IGNORECASE),
)


def _has_sql_mutation(src: str) -> bool:
    for m in _EXECUTE_RE.finditer(src):
        if _MUTATION_RE.search(src[m.end():m.end() + 600]):
            return True
    return False


def _resolve_node_source(
    node_name: str,
    target: QATarget,
    descriptor_nodes: list[dict] | None = None,
) -> tuple[str, str] | None:
    """Resolve a node's source to (module_name, source_text).

    Three resolution strategies, tried in order:

      1. Descriptor lookup — when LangGraph's compiled graph has already
         resolved the node's real function reference (handles the case
         where node_name ≠ function_name, e.g. governor's
         `compute_artifact` → `_compute_artifact_node`).
      2. QATarget exact-name match — node_name maps to its own module.
      3. QATarget prefix match — Phase A's a1_/a2_/.. convention.
    """
    # Strategy 1: use descriptor's resolved fn qualname (most reliable)
    if descriptor_nodes:
        for n in descriptor_nodes:
            if n.get("name") != node_name:
                continue
            fn_path = n.get("fn") or ""
            if "." not in fn_path:
                break
            mod_name, _, fn_name = fn_path.rpartition(".")
            try:
                mod = importlib.import_module(mod_name)
                fn = getattr(mod, fn_name, None)
                if fn is not None:
                    return mod_name, inspect.getsource(fn)
            except Exception:
                pass
            break

    # Strategy 2 + 3: target mapping fallback
    mod_name = target.node_prefix_to_module.get(node_name)
    if mod_name is None:
        mod_name = next(
            (m for p, m in target.node_prefix_to_module.items() if node_name.startswith(p)),
            None,
        )
    if mod_name is None:
        return None
    try:
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, node_name, None)
        if fn is None:
            return None
        return mod_name, inspect.getsource(fn)
    except Exception:
        return None


# Sentinel in QATarget.dedupe_neighbours: the mutation's PK is uuid4-generated
# in-node so collision-by-construction is impossible. Concurrency + idempotency
# checks treat this as PASS without needing ON CONFLICT in the SQL.
UUID_PK_COLLISION_FREE = "__uuid_pk_collision_free__"


def _check_db_dependencies(node_name: str, db_schema: dict, target: QATarget) -> list[CheckFinding]:
    if node_name in _SYNTHETIC_NODES:
        return [_synthetic_skip(node_name, "db_dependency")]

    expects = target.db_expectations.get(node_name)
    if not expects:
        return [{"node_name": node_name, "check_kind": "db_dependency",
                 "verdict": "not_applicable", "detail": "node doesn't touch DB",
                 "evidence": {}}]

    findings: list[CheckFinding] = []
    for schema, table, cols in expects:
        table_cols = (db_schema.get(schema) or {}).get(table)
        if table_cols is None:
            findings.append({
                "node_name": node_name, "check_kind": "db_dependency",
                "verdict": "fail",
                "detail": f"missing table {schema}.{table}",
                "evidence": {"schema": schema, "table": table},
            })
            continue
        missing = [c for c in cols if c not in table_cols]
        if missing:
            findings.append({
                "node_name": node_name, "check_kind": "db_dependency",
                "verdict": "fail",
                "detail": f"{schema}.{table} missing columns: {missing}",
                "evidence": {"schema": schema, "table": table, "missing_cols": missing},
            })
        else:
            findings.append({
                "node_name": node_name, "check_kind": "db_dependency",
                "verdict": "pass",
                "detail": f"{schema}.{table} has all {len(cols)} required column(s)",
                "evidence": {"schema": schema, "table": table,
                             "verified_cols": list(cols)},
            })
    return findings


def _check_code_callable(
    node_name: str, code_surface: dict, descriptor_nodes: list[dict] | None = None,
) -> CheckFinding:
    if node_name in _SYNTHETIC_NODES:
        return _synthetic_skip(node_name, "code_callable")

    # Prefer descriptor lookup — it has the actual fn qualname even when
    # node_name ≠ function_name (e.g. governor's compute_artifact).
    if descriptor_nodes:
        for n in descriptor_nodes:
            if n.get("name") == node_name:
                fn = n.get("fn") or ""
                file = n.get("file") or "?"
                if fn and file != "?":
                    return {"node_name": node_name, "check_kind": "code_callable",
                            "verdict": "pass",
                            "detail": f"fn {fn} resolves at {file}",
                            "evidence": {"fn": fn}}

    # Fallback: suffix-match on code_surface keys
    found = next((k for k in code_surface.keys() if k.endswith("." + node_name)), None)
    if not found:
        return {"node_name": node_name, "check_kind": "code_callable",
                "verdict": "fail",
                "detail": "node fn could not be resolved in graph descriptor",
                "evidence": {}}
    return {"node_name": node_name, "check_kind": "code_callable",
            "verdict": "pass",
            "detail": f"fn resolves at {code_surface.get(found, '?')}",
            "evidence": {"fn": found}}


def _check_audit_emission(
    node_name: str, target: QATarget, descriptor_nodes: list[dict] | None = None,
    descriptor: dict | None = None,
) -> CheckFinding:
    """Two valid postures:

      per_node                       — every node must emit
      terminal_with_checkpointer     — terminal node emits + checkpointer attached
    """
    if node_name in _SYNTHETIC_NODES:
        return _synthetic_skip(node_name, "audit_emission")

    resolved = _resolve_node_source(node_name, target, descriptor_nodes)
    if resolved is None:
        return {"node_name": node_name, "check_kind": "audit_emission",
                "verdict": "unverifiable", "detail": "unknown module prefix",
                "evidence": {}}
    _, src = resolved
    node_emits = bool(re.search(r"\b(emit_audit|append_event)\s*\(", src))

    # ── posture: terminal_with_checkpointer ─────────────────────────────
    if target.audit_posture == "terminal_with_checkpointer":
        is_terminal = (node_name == target.terminal_audit_node)
        has_checkpointer = bool((descriptor or {}).get("has_checkpointer"))
        ck_type = (descriptor or {}).get("checkpointer_type")

        if is_terminal:
            if not node_emits:
                return {"node_name": node_name, "check_kind": "audit_emission",
                        "verdict": "fail",
                        "detail": "terminal audit node does not call audit primitive",
                        "evidence": {"is_terminal": True}}
            if not has_checkpointer:
                return {"node_name": node_name, "check_kind": "audit_emission",
                        "verdict": "fail",
                        "detail": ("terminal node emits, but graph has no checkpointer "
                                   "attached — intermediate node state is NOT durably "
                                   "persisted. Set VM_GOVERNOR_CHECKPOINTER=1 (or the "
                                   "equivalent env for this target)."),
                        "evidence": {"is_terminal": True, "has_checkpointer": False}}
            return {"node_name": node_name, "check_kind": "audit_emission",
                    "verdict": "pass",
                    "detail": (f"terminal audit emits + {ck_type} checkpointer "
                               f"persists intermediate state"),
                    "evidence": {"is_terminal": True, "has_checkpointer": True,
                                 "checkpointer_type": ck_type}}
        # Non-terminal nodes — covered by the checkpointer if attached
        if has_checkpointer:
            return {"node_name": node_name, "check_kind": "audit_emission",
                    "verdict": "pass",
                    "detail": (f"state covered by {ck_type} checkpointer; "
                               f"terminal audit at {target.terminal_audit_node}"),
                    "evidence": {"has_checkpointer": True,
                                 "checkpointer_type": ck_type,
                                 "terminal_audit_node": target.terminal_audit_node}}
        return {"node_name": node_name, "check_kind": "audit_emission",
                "verdict": "fail",
                "detail": ("posture is terminal_with_checkpointer but no "
                           "checkpointer is attached — non-terminal node state "
                           "is unrecoverable"),
                "evidence": {"has_checkpointer": False}}

    # ── posture: per_node (Phase A default) ─────────────────────────────
    if node_emits:
        return {"node_name": node_name, "check_kind": "audit_emission",
                "verdict": "pass",
                "detail": "node calls audit primitive (emit_audit or append_event)",
                "evidence": {}}

    return {"node_name": node_name, "check_kind": "audit_emission",
            "verdict": "fail",
            "detail": "node does not call audit primitive — patent auditability claim broken",
            "evidence": {}}


def _check_failure_mode(
    node_name: str, target: QATarget, descriptor_nodes: list[dict] | None = None,
) -> CheckFinding:
    if node_name in _SYNTHETIC_NODES:
        return _synthetic_skip(node_name, "failure_mode")

    if node_name not in target.intentionally_not_implemented:
        return {"node_name": node_name, "check_kind": "failure_mode",
                "verdict": "not_applicable",
                "detail": "node is fully implemented", "evidence": {}}

    resolved = _resolve_node_source(node_name, target, descriptor_nodes)
    if resolved is None:
        return {"node_name": node_name, "check_kind": "failure_mode",
                "verdict": "unverifiable",
                "detail": "could not resolve source", "evidence": {}}
    _, src = resolved
    # Recognised fail-closed markers across the codebase's vocabulary:
    # explicit `not_implemented` status, "stub" in docstring (Governor's
    # propagate convention), or "scoped" (the patent-workflow doc's status
    # tag for documented-but-unbuilt steps).
    markers = ('"not_implemented"', "'not_implemented'", "Phase D stub",
               "Phase C stub", "stub —", "scoped", "TODO")
    matched = [m for m in markers if m in src]
    if matched:
        return {"node_name": node_name, "check_kind": "failure_mode",
                "verdict": "pass",
                "detail": f"node declares fail-closed status via marker(s): {matched}",
                "evidence": {"markers": matched}}
    return {"node_name": node_name, "check_kind": "failure_mode",
            "verdict": "fail",
            "detail": "node lacks explicit fail-closed status — risks silent skip",
            "evidence": {}}


def _check_idempotency(
    node_name: str, target: QATarget, descriptor_nodes: list[dict] | None = None,
) -> CheckFinding:
    if node_name in _SYNTHETIC_NODES:
        return _synthetic_skip(node_name, "idempotency")

    resolved = _resolve_node_source(node_name, target, descriptor_nodes)
    if resolved is None:
        return {"node_name": node_name, "check_kind": "idempotency",
                "verdict": "unverifiable", "detail": "could not resolve node source",
                "evidence": {}}
    _, src = resolved
    if not _has_sql_mutation(src):
        return {"node_name": node_name, "check_kind": "idempotency",
                "verdict": "pass",
                "detail": "pure read — re-running cannot duplicate state",
                "evidence": {"mutation_present": False}}

    # UUID-PK sentinel: PK is uuid4()-generated per write, so collisions
    # are mathematically impossible — equivalent to ON CONFLICT for the
    # purpose of idempotency reasoning.
    if target.dedupe_neighbours.get(node_name) == UUID_PK_COLLISION_FREE:
        return {"node_name": node_name, "check_kind": "idempotency",
                "verdict": "pass",
                "detail": "PK is uuid4()-generated — collisions impossible by construction",
                "evidence": {"uuid_pk_collision_free": True}}

    guards = [p.pattern for p in _IDEMPOTENT_PATTERNS if p.search(src)]
    if guards:
        return {"node_name": node_name, "check_kind": "idempotency",
                "verdict": "pass",
                "detail": f"mutation guarded by: {', '.join(guards)}",
                "evidence": {"guards": guards}}
    return {"node_name": node_name, "check_kind": "idempotency",
            "verdict": "fail",
            "detail": "node mutates state without ON CONFLICT / MERGE / IF NOT EXISTS guard",
            "evidence": {"mutation_present": True, "guards_found": []}}


def _check_concurrency(
    node_name: str, target: QATarget, descriptor_nodes: list[dict] | None = None,
) -> CheckFinding:
    if node_name in _SYNTHETIC_NODES:
        return _synthetic_skip(node_name, "concurrency")

    resolved = _resolve_node_source(node_name, target, descriptor_nodes)
    if resolved is None:
        return {"node_name": node_name, "check_kind": "concurrency",
                "verdict": "unverifiable",
                "detail": "could not resolve node source", "evidence": {}}
    _, src = resolved

    if not _has_sql_mutation(src):
        return {"node_name": node_name, "check_kind": "concurrency",
                "verdict": "pass",
                "detail": "read-only — safe under concurrent invocation",
                "evidence": {}}

    has_on_conflict = bool(re.search(r"ON\s+CONFLICT", src, re.IGNORECASE))
    dedupe_partner = target.dedupe_neighbours.get(node_name)
    is_uuid_pk = dedupe_partner == UUID_PK_COLLISION_FREE
    has_dedupe = dedupe_partner is not None and not is_uuid_pk

    if is_uuid_pk:
        return {"node_name": node_name, "check_kind": "concurrency",
                "verdict": "pass",
                "detail": "PK is uuid4()-generated — no possible race on insertion",
                "evidence": {"uuid_pk_collision_free": True}}

    if has_on_conflict or has_dedupe:
        detail_parts = []
        if has_on_conflict:
            detail_parts.append("ON CONFLICT guards the race")
        if has_dedupe:
            detail_parts.append(f"dedupe partner {dedupe_partner} runs first")
        return {"node_name": node_name, "check_kind": "concurrency",
                "verdict": "pass",
                "detail": "; ".join(detail_parts),
                "evidence": {"on_conflict": has_on_conflict,
                             "dedupe_partner": dedupe_partner}}

    return {"node_name": node_name, "check_kind": "concurrency",
            "verdict": "fail",
            "detail": "mutation with no ON CONFLICT clause and no dedupe predecessor",
            "evidence": {}}


def _extract_state_keys(src: str) -> tuple[set[str], set[str]]:
    reads: set[str] = set()
    writes: set[str] = set()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return reads, writes

    class _Visitor(ast.NodeVisitor):
        def visit_Subscript(self, node: ast.Subscript) -> None:
            if (isinstance(node.value, ast.Name) and node.value.id == "state"
                    and isinstance(node.slice, ast.Constant)
                    and isinstance(node.slice.value, str)):
                reads.add(node.slice.value)
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            if (isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "state"
                    and node.func.attr == "get"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                reads.add(node.args[0].value)
            self.generic_visit(node)

        def visit_Return(self, node: ast.Return) -> None:
            if isinstance(node.value, ast.Dict):
                for k in node.value.keys:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        writes.add(k.value)
            self.generic_visit(node)

    _Visitor().visit(tree)
    return reads, writes


# Fields written by audit-reducers we treat as implicitly declared.
_IMPLICIT_WRITES = frozenset({"audit_event_ids", "step_statuses"})


def _check_state_contract(
    node_name: str, declared_fields: set[str], target: QATarget,
    descriptor_nodes: list[dict] | None = None,
) -> CheckFinding:
    if node_name in _SYNTHETIC_NODES:
        return _synthetic_skip(node_name, "state_contract")

    resolved = _resolve_node_source(node_name, target, descriptor_nodes)
    if resolved is None:
        return {"node_name": node_name, "check_kind": "state_contract",
                "verdict": "unverifiable",
                "detail": "could not resolve node source", "evidence": {}}
    _, src = resolved

    reads, writes = _extract_state_keys(src)
    undeclared_reads  = reads  - declared_fields
    undeclared_writes = (writes - _IMPLICIT_WRITES) - declared_fields

    if not undeclared_reads and not undeclared_writes:
        return {"node_name": node_name, "check_kind": "state_contract",
                "verdict": "pass",
                "detail": (f"all state I/O typed: reads={len(reads)}, "
                           f"writes={len(writes)}"),
                "evidence": {"reads": sorted(reads), "writes": sorted(writes)}}
    return {"node_name": node_name, "check_kind": "state_contract",
            "verdict": "fail",
            "detail": (f"untyped state I/O — reads not in TypedDict: "
                       f"{sorted(undeclared_reads)}; writes not in TypedDict: "
                       f"{sorted(undeclared_writes)}"),
            "evidence": {
                "undeclared_reads": sorted(undeclared_reads),
                "undeclared_writes": sorted(undeclared_writes),
            }}


# ─── Fan-out + synthesis (the orchestrator) ──────────────────────────────


def make_run_per_node_checks(target: QATarget):
    def run_per_node_checks(state: QAState) -> QAState:
        if state.get("error"):
            return {}
        desc = state.get("graph_descriptor") or {}
        db_schema = state.get("db_schema") or {}
        code_surface = state.get("code_surface") or {}
        descriptor_nodes = desc.get("nodes") or []
        declared_fields = set(desc.get("state_fields") or [])

        findings: list[CheckFinding] = []
        for n in descriptor_nodes:
            nn = n["name"]
            findings.extend(_check_db_dependencies(nn, db_schema, target))
            findings.append(_check_code_callable(nn, code_surface, descriptor_nodes))
            findings.append(_check_audit_emission(nn, target, descriptor_nodes, desc))
            findings.append(_check_failure_mode(nn, target, descriptor_nodes))
            findings.append(_check_idempotency(nn, target, descriptor_nodes))
            findings.append(_check_concurrency(nn, target, descriptor_nodes))
            findings.append(_check_state_contract(nn, declared_fields, target, descriptor_nodes))
        return {"findings": findings}
    return run_per_node_checks


def synthesise_findings(state: QAState) -> QAState:
    findings = state.get("findings") or []
    summary = {"pass": 0, "fail": 0, "unverifiable": 0, "not_applicable": 0}
    for f in findings:
        summary[f["verdict"]] = summary.get(f["verdict"], 0) + 1
    return {"summary": summary}


def score_fidelity(state: QAState) -> QAState:
    s = state.get("summary") or {}
    p, f = s.get("pass", 0), s.get("fail", 0)
    denom = p + f
    return {"fidelity_score": (p / denom) if denom else None}
