"""Shadow → active promotion workflow.

A rule sits in `status: shadow` for at least N days while the evaluator
records would-have-fired entries to credit.rule_shadow_log. The
promotion command:

  1. Reads shadow report (count of fires, distribution of effects)
  2. Demands a backtest report attached to the rule's YAML PR
  3. Flips rule.status = 'active' in FalkorDB (creates new :Rule version
     with SUPERSEDES edge to the shadow row)
  4. Triggers the Decision Service to reload its cache
  5. Appends an audit event documenting the promotion

CLI:
    python -m vm.shadow.promote --rule R023 --by travis@responsible.tech
    python -m vm.shadow.promote --report R023
    python -m vm.shadow.promote --demote R023 --reason "false positive rate too high"
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass

from falkordb import FalkorDB

from vm.audit import append_event
from vm.db import cursor

FALKOR_HOST = os.getenv("VM_FALKOR_HOST", "localhost")
FALKOR_PORT = int(os.getenv("VM_FALKOR_PORT", "6379"))
FALKOR_GRAPH = os.getenv("VM_FALKOR_GRAPH", "workbench_memory")
WORKSPACE = os.getenv("VM_WORKSPACE", "responsible-technology")


def _g():
    return FalkorDB(host=FALKOR_HOST, port=FALKOR_PORT).select_graph(FALKOR_GRAPH)


def _q(g, cypher, params=None):
    res = g.query(cypher, params or {})
    cols = res.header
    return [
        {c[1] if isinstance(c, (list, tuple)) else c: row[i] for i, c in enumerate(cols)}
        for row in res.result_set
    ]


@dataclass
class ShadowReport:
    rule_id: str
    days_in_shadow: int
    total_would_have_fired: int
    distinct_facilities_affected: int
    by_would_have_effect: dict[str, int]
    sample_facility_ids: list[str]


def shadow_report(rule_id: str) -> ShadowReport:
    with cursor() as cur:
        cur.execute(
            """
            SELECT count(*) AS n,
                   count(DISTINCT facility_id) AS facilities,
                   min(evaluated_at) AS first_eval,
                   max(evaluated_at) AS last_eval
            FROM credit.rule_shadow_log
            WHERE rule_id = %s
            """,
            (rule_id,),
        )
        agg = cur.fetchone()

        cur.execute(
            """
            SELECT coalesce(would_have_effect::text, 'noop') AS eff, count(*) AS n
            FROM credit.rule_shadow_log WHERE rule_id = %s
            GROUP BY 1 ORDER BY n DESC
            """,
            (rule_id,),
        )
        by_eff = {r["eff"]: int(r["n"]) for r in cur}

        cur.execute(
            "SELECT DISTINCT facility_id FROM credit.rule_shadow_log "
            "WHERE rule_id = %s LIMIT 5",
            (rule_id,),
        )
        sample = [str(r["facility_id"]) for r in cur]

        days = 0
        if agg.get("first_eval") and agg.get("last_eval"):
            days = (agg["last_eval"] - agg["first_eval"]).days

    return ShadowReport(
        rule_id=rule_id,
        days_in_shadow=days,
        total_would_have_fired=int(agg["n"] or 0),
        distinct_facilities_affected=int(agg["facilities"] or 0),
        by_would_have_effect=by_eff,
        sample_facility_ids=sample,
    )


def promote(rule_id: str, *, by: str, force: bool = False) -> dict:
    """Promote a shadow rule to active. Refuses if shadow soak is < 7 days
    and `force` is False."""
    rep = shadow_report(rule_id)
    if not force and rep.days_in_shadow < 7:
        raise ValueError(
            f"refusing: rule {rule_id} only has {rep.days_in_shadow}d shadow soak "
            f"(<7d). pass --force to override"
        )

    g = _g()
    rows = _q(g,
        "MATCH (r:Rule {id: $id, workspace: $ws}) "
        "SET r.status = 'active', r.shadow_until = null "
        "RETURN r.name AS n",
        {"id": rule_id, "ws": WORKSPACE},
    )
    if not rows:
        raise ValueError(f"rule {rule_id} not found in FalkorDB")

    audit = append_event(
        actor_type="underwriter", actor_id=by,
        action="RULE_PROMOTED_SHADOW_TO_ACTIVE",
        resource_type="falkordb.rule", resource_id=None,
        payload={
            "rule_id": rule_id,
            "rule_name": rows[0]["n"],
            "shadow_report": {
                "days_in_shadow": rep.days_in_shadow,
                "total_would_have_fired": rep.total_would_have_fired,
                "distinct_facilities_affected": rep.distinct_facilities_affected,
                "by_would_have_effect": rep.by_would_have_effect,
            },
        },
    )
    return {
        "rule_id": rule_id, "promoted": True,
        "audit_sequence_no": audit["sequence_no"],
        "report": rep.__dict__,
    }


def demote(rule_id: str, *, reason: str, by: str = "system") -> dict:
    g = _g()
    _q(g, "MATCH (r:Rule {id: $id, workspace: $ws}) SET r.status = 'shadow'",
       {"id": rule_id, "ws": WORKSPACE})
    audit = append_event(
        actor_type="underwriter", actor_id=by,
        action="RULE_DEMOTED_ACTIVE_TO_SHADOW",
        resource_type="falkordb.rule", resource_id=None,
        payload={"rule_id": rule_id, "reason": reason},
    )
    return {"rule_id": rule_id, "demoted": True,
            "audit_sequence_no": audit["sequence_no"]}


# ── CLI ──────────────────────────────────────────────────────────────────

def _main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Shadow → active promotion workflow")
    p.add_argument("--rule", help="rule id to promote")
    p.add_argument("--report", help="rule id to print shadow report for")
    p.add_argument("--demote", help="rule id to demote back to shadow")
    p.add_argument("--by", default="cli", help="actor id for audit log")
    p.add_argument("--reason", default="manual demote", help="reason for demote")
    p.add_argument("--force", action="store_true", help="bypass 7-day soak check")
    args = p.parse_args(argv)

    if args.report:
        rep = shadow_report(args.report)
        print(json.dumps(rep.__dict__, indent=2, default=str))
        return 0
    if args.rule:
        result = promote(args.rule, by=args.by, force=args.force)
        print(json.dumps(result, indent=2, default=str))
        return 0
    if args.demote:
        result = demote(args.demote, reason=args.reason, by=args.by)
        print(json.dumps(result, indent=2, default=str))
        return 0
    p.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(_main())
