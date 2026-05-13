"""The ten deterministic nodes that walk a `credit.limit_event` into a
fully-cited ECOA Reg B notice.

Topology (linear, no conditional edges in replay mode):

    load_limit_event
        → load_audit_chain
            → verify_chain_integrity   (HARD GATE — 422 if break)
                → load_winning_rule
                    → load_contributing_rules
                        → walk_carries     (CARRIES → :ReasonCode)
                            → walk_cites   (CITES   → :Reference)
                                → walk_governed_by (GOVERNED_BY → :Jurisdiction)
                                    → render_notice
                                        → differential_check

Every node:
  - is deterministic (no randomness, no wall-clock, no LLM)
  - updates only the fields it owns (TypedDict total=False lets the merge
    work cleanly under LangGraph's reducer)
  - raises a typed `DecisionError` subclass on its own failure mode so
    the FastAPI router can map to the right HTTP status
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from falkordb import FalkorDB

from vm.audit import verify_chain
from vm.db import cursor
from vm.decisions.errors import (
    ChainIntegrityError,
    EventNotFoundError,
)
from vm.decisions.notice import render_notice as _render_notice
from vm.decisions.state import ExplainState

log = logging.getLogger("vm.decisions")

WORKSPACE = os.getenv("VM_WORKSPACE", "responsible-technology")


def _falkor():
    """One FalkorDB graph handle per call — connection pooling is the
    driver's job; we just hand back a graph object."""
    db = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "localhost"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    )
    return db.select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))


def _rows(res) -> list[dict[str, Any]]:
    """Coerce a FalkorDB QueryResult into list[dict] keyed by RETURN aliases."""
    cols = res.header
    return [
        {
            (c[1] if isinstance(c, (list, tuple)) else c): row[i]
            for i, c in enumerate(cols)
        }
        for row in res.result_set
    ]


# ── 1. load_limit_event ────────────────────────────────────────────────

def load_limit_event(state: ExplainState) -> ExplainState:
    """Pull the `credit.limit_event` row by `event_id`."""
    event_id = state["event_id"]
    with cursor() as cur:
        cur.execute(
            "SELECT event_id, facility_id, previous_limit, new_limit, delta, "
            "       change_type, trigger_source, rule_id, rule_version, "
            "       actor_id, reason_code, reason_narrative, "
            "       contributing_rules, feature_snapshot, "
            "       rule_versions_hash, compiled_artifact_id, "
            "       effective_at, created_at "
            "FROM credit.limit_event WHERE event_id = %s",
            (event_id,),
        )
        row = cur.fetchone()
    if not row:
        raise EventNotFoundError(f"credit.limit_event {event_id!r} not found")

    # Coerce non-JSON-serialisable types (uuid, decimal, datetime) up-front
    # so downstream nodes can pickle/serialise state without surprises.
    def _coerce(v: Any) -> Any:
        if v is None or isinstance(v, (str, int, float, bool, dict, list)):
            return v
        return str(v)
    row = {k: _coerce(v) for k, v in row.items()}

    state["limit_event"] = row
    state["rule_versions_hash"] = row.get("rule_versions_hash")
    state["compiled_artifact_id"] = row.get("compiled_artifact_id")
    state["feature_snapshot"] = row.get("feature_snapshot") or {}
    return state


# ── 2. load_audit_chain ────────────────────────────────────────────────

def load_audit_chain(state: ExplainState) -> ExplainState:
    """Pull every `audit.event_log` row scoped to this `event_id`,
    oldest first. The full payload + hash columns come along so a
    skeptical reader can recompute integrity on their own."""
    event_id = state["event_id"]
    with cursor() as cur:
        cur.execute(
            "SELECT log_id, sequence_no, actor_type, actor_id, action, "
            "       resource_type, resource_id, payload, payload_hash, "
            "       previous_hash, row_hash, occurred_at "
            "FROM audit.event_log "
            "WHERE resource_type = 'credit.limit_event' "
            "  AND resource_id = %s "
            "ORDER BY sequence_no ASC",
            (event_id,),
        )
        rows = []
        for r in cur:
            rows.append({
                k: (v if isinstance(v, (str, int, float, bool, dict, list, type(None))) else str(v))
                for k, v in r.items()
            })
    state["audit_chain_segment"] = rows
    return state


# ── 3. verify_chain_integrity ──────────────────────────────────────────

def verify_chain_integrity(state: ExplainState) -> ExplainState:
    """Walk the FULL `audit.event_log` hash chain and abort if any link
    is broken. Trust-first: a corrupted chain anywhere invalidates the
    integrity of every event after it, including ours."""
    ok, breaks = verify_chain()
    state["chain_intact"] = bool(ok)
    if not ok:
        raise ChainIntegrityError(
            f"audit.event_log hash chain is broken at {len(breaks)} "
            f"location(s); explanation refused.",
            breaks=breaks[:10],
        )
    return state


# ── 4. load_winning_rule ───────────────────────────────────────────────

def load_winning_rule(state: ExplainState) -> ExplainState:
    """Pull the `:Rule` node whose effect won the conflict-resolution
    sort. The id comes from `limit_event.rule_id`. Tolerates NULL
    (clean AUTHORISE with no rule firing)."""
    rid = (state.get("limit_event") or {}).get("rule_id")
    if not rid:
        state["winning_rule"] = {}
        return state
    g = _falkor()
    rows = _rows(g.query(
        """
        MATCH (r:Rule {id: $rid, workspace: $ws})
        RETURN r.id AS id, r.name AS name, r.tier AS tier,
               r.effect AS effect, r.priority AS priority,
               r.status AS status, r.version AS version,
               r.condition_dsl AS condition_dsl,
               r.description AS description,
               r.threshold_provenance AS threshold_provenance
        """,
        {"rid": rid, "ws": WORKSPACE},
    ))
    state["winning_rule"] = rows[0] if rows else {"id": rid, "name": None}
    return state


# ── 5. load_contributing_rules ─────────────────────────────────────────

def _extract_contributing_ids(raw: Any) -> list[str]:
    """`limit_event.contributing_rules` is jsonb. Today it's written as
    a list of dicts; older rows may store list[str]. Be permissive on
    read, strict on write (the LIVE-mode node owns the format)."""
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    if isinstance(raw, list) and raw:
        if isinstance(raw[0], dict):
            return [r.get("rule_id") for r in raw if r.get("rule_id")]
        if isinstance(raw[0], str):
            return list(raw)
    return []


def load_contributing_rules(state: ExplainState) -> ExplainState:
    """Pull every `:Rule` that fired on the original decision. Order is
    rank-stable: same order as in `limit_event.contributing_rules`."""
    raw = (state.get("limit_event") or {}).get("contributing_rules") or []
    rule_ids = _extract_contributing_ids(raw)

    # Always include the winner even if not present in contributing_rules
    # (legacy rows may have NULL contributing_rules but a populated rule_id).
    win_id = (state.get("winning_rule") or {}).get("id")
    if win_id and win_id not in rule_ids:
        rule_ids = [win_id, *rule_ids]

    if not rule_ids:
        state["contributing_rules"] = []
        return state

    g = _falkor()
    rows = _rows(g.query(
        """
        MATCH (r:Rule) WHERE r.id IN $ids AND r.workspace = $ws
        RETURN r.id AS id, r.name AS name, r.tier AS tier,
               r.effect AS effect, r.priority AS priority,
               r.status AS status, r.version AS version,
               r.condition_dsl AS condition_dsl,
               r.description AS description,
               r.threshold_provenance AS threshold_provenance
        """,
        {"ids": rule_ids, "ws": WORKSPACE},
    ))
    by_id = {r["id"]: r for r in rows}
    # Preserve rank order from the original decision; drop any id that
    # no longer exists in the graph (logged separately as a stat).
    ordered = [by_id[i] for i in rule_ids if i in by_id]
    state["contributing_rules"] = ordered
    return state


# ── 6. walk_carries ────────────────────────────────────────────────────

def walk_carries(state: ExplainState) -> ExplainState:
    """For every contributing rule, follow `CARRIES → :ReasonCode`."""
    rule_ids = [r["id"] for r in (state.get("contributing_rules") or []) if r.get("id")]
    if not rule_ids:
        state["reason_codes"] = []
        return state
    g = _falkor()
    rows = _rows(g.query(
        """
        MATCH (r:Rule)-[:CARRIES]->(rc:ReasonCode)
        WHERE r.id IN $ids AND r.workspace = $ws
        RETURN DISTINCT rc.code AS code,
               rc.description AS description,
               rc.ecoa_category AS ecoa_category
        """,
        {"ids": rule_ids, "ws": WORKSPACE},
    ))
    state["reason_codes"] = rows
    return state


# ── 7. walk_cites ──────────────────────────────────────────────────────

def walk_cites(state: ExplainState) -> ExplainState:
    """For every contributing rule, follow `CITES → :Reference`. This
    is the regulator-facing authority chain."""
    rule_ids = [r["id"] for r in (state.get("contributing_rules") or []) if r.get("id")]
    if not rule_ids:
        state["citations"] = []
        return state
    g = _falkor()
    rows = _rows(g.query(
        """
        MATCH (r:Rule)-[:CITES]->(ref:Reference)
        WHERE r.id IN $ids AND r.workspace = $ws
        RETURN DISTINCT ref.source AS source,
               ref.title AS title,
               ref.url AS url,
               ref.retrieved_at AS retrieved_at
        """,
        {"ids": rule_ids, "ws": WORKSPACE},
    ))
    state["citations"] = rows
    return state


# ── 8. walk_governed_by ────────────────────────────────────────────────

def walk_governed_by(state: ExplainState) -> ExplainState:
    """For every contributing rule, follow `GOVERNED_BY → :Jurisdiction`."""
    rule_ids = [r["id"] for r in (state.get("contributing_rules") or []) if r.get("id")]
    if not rule_ids:
        state["jurisdictions"] = []
        return state
    g = _falkor()
    rows = _rows(g.query(
        """
        MATCH (r:Rule)-[:GOVERNED_BY]->(j:Jurisdiction)
        WHERE r.id IN $ids AND r.workspace = $ws
        RETURN DISTINCT j.code AS code,
               j.name AS name,
               j.regulator AS regulator
        """,
        {"ids": rule_ids, "ws": WORKSPACE},
    ))
    state["jurisdictions"] = rows
    return state


# ── 9. render_notice ───────────────────────────────────────────────────

def render_notice(state: ExplainState) -> ExplainState:
    """Assemble the ECOA Reg B notice text from gathered state. Pure
    function — see `vm.decisions.notice.render_notice` for the contract."""
    state["notice"] = _render_notice(
        limit_event=state.get("limit_event") or {},
        winning_rule=state.get("winning_rule") or {},
        reason_codes=state.get("reason_codes") or [],
        citations=state.get("citations") or [],
        jurisdictions=state.get("jurisdictions") or [],
        feature_snapshot=state.get("feature_snapshot") or {},
    )
    return state


# ── 10. differential_check ────────────────────────────────────────────

def _legacy_explain(event_id: str) -> dict[str, Any]:
    """Call the legacy Python explainer. Imported lazily so a broken
    legacy never breaks the LangGraph run; we just record the
    divergence and move on.

    Targets `_legacy_explain_decision` (PRIVATE), NOT the public
    `explain_decision` — the latter now invokes this graph, so calling
    it from here would loop forever. The private legacy is kept in
    place precisely for this differential test (ADR-015 clause 7)."""
    from vm.chat.tools import _legacy_explain_decision as _legacy
    try:
        return _legacy(event_id) or {}
    except Exception as e:
        log.warning("legacy _legacy_explain_decision raised: %s", e)
        return {"_error": str(e)}


def differential_check(state: ExplainState) -> ExplainState:
    """Compare the LangGraph result against the legacy Python implementation.

    Structural comparison — we don't compare the rendered text (the
    legacy doesn't render a notice string; it returns structured fields).
    The fields we cross-check are the load-bearing ones for ECOA
    defensibility:
        - winning rule id
        - reason codes
        - citations

    Disagreement writes a row to `audit.explain_divergence`. The
    response always carries the agreement status either way.
    """
    event_id = state["event_id"]
    legacy = _legacy_explain(event_id)

    legacy_rule_id = (legacy.get("rule") or {}).get("id") or legacy.get("rule_id")
    our_rule_id = (state.get("winning_rule") or {}).get("id")

    legacy_codes = set(filter(None, (legacy.get("rule") or {}).get("reason_codes") or []))
    our_codes = {(rc.get("code") or "") for rc in (state.get("reason_codes") or []) if rc.get("code")}

    legacy_citations = set(filter(None, (legacy.get("rule") or {}).get("citations") or []))
    our_citations = {(c.get("source") or "") for c in (state.get("citations") or []) if c.get("source")}

    diffs: list[str] = []
    if (legacy_rule_id or None) != (our_rule_id or None):
        diffs.append(f"winning_rule.id: legacy={legacy_rule_id!r} new={our_rule_id!r}")
    if legacy_codes != our_codes:
        diffs.append(
            f"reason_codes: legacy_only={sorted(legacy_codes - our_codes)} "
            f"new_only={sorted(our_codes - legacy_codes)}"
        )
    if legacy_citations != our_citations:
        diffs.append(
            f"citations: legacy_only={sorted(legacy_citations - our_citations)} "
            f"new_only={sorted(our_citations - legacy_citations)}"
        )

    agreed = not diffs
    if not agreed:
        with cursor() as cur:
            cur.execute(
                "INSERT INTO audit.explain_divergence "
                "(event_id, langgraph_notice, legacy_notice, diff) "
                "VALUES (%s, %s, %s, %s::jsonb)",
                (
                    event_id,
                    state.get("notice") or "",
                    json.dumps(legacy, default=str),
                    json.dumps(diffs),
                ),
            )

    state["differential"] = {
        "agreed": agreed,
        "legacy_summary": {
            "rule_id": legacy_rule_id,
            "reason_codes": sorted(legacy_codes),
            "citations": sorted(legacy_citations),
        },
        "diffs": diffs,
    }
    return state
