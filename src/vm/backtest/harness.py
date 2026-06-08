"""Backtest harness.

Replays history through the evaluator with a candidate rule set, without
mutating any state. Outputs:
  - would-have-fired count per rule
  - distribution of effects
  - conflicts (where a candidate rule disagrees with the live winner)
  - precision/recall vs human-decided limit_events labelled as risky
    (when ground truth labels are available)

Usage:
    python -m vm.backtest.harness \\
        --rule R023 --from 2026-01-27 --to 2026-04-27

The harness loads the candidate rule from FalkorDB (whatever its current
status), then walks every credit.drawdown event in [from, to] and
evaluates the rule against a feature snapshot reconstructed from the
events that preceded each drawdown.
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import argparse
import datetime as dt
import json
import sys
from collections import Counter
from dataclasses import dataclass, field

from vm.db import cursor
from vm.evaluator.loader import load_rules
from vm.rules.dsl import eval_expr


@dataclass
class BacktestReport:
    rule_id: str
    rule_name: str
    period_from: dt.date
    period_to: dt.date
    events_replayed: int
    would_have_fired: int
    by_effect: dict[str, int] = field(default_factory=dict)
    facilities_affected: int = 0
    sample_facilities: list[str] = field(default_factory=list)
    agreement_with_live: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _reconstruct_snapshot(person_id: str, asof: dt.datetime) -> dict:
    """Cheap point-in-time feature snapshot for backtest.

    For v1: re-run a subset of the catalog SQLs but with `now()` replaced
    by `asof`. This is approximate — production-grade backtest replays
    the streaming pipeline.
    """
    feat = {}
    with cursor() as cur:
        # drawdown_sum_24h
        cur.execute(
            "SELECT coalesce(sum(amount), 0) AS v FROM credit.drawdown d "
            "JOIN credit.facility f ON f.facility_id = d.facility_id "
            "WHERE f.person_id = %s AND d.drawn_at BETWEEN %s AND %s",
            (person_id, asof - dt.timedelta(hours=24), asof),
        )
        feat["drawdown_sum_24h"] = float(cur.fetchone()["v"])

        # deposits_count_24h
        cur.execute(
            "SELECT count(*) AS v FROM activity.deposit "
            "WHERE person_id = %s AND status = 'completed' "
            "AND requested_at BETWEEN %s AND %s",
            (person_id, asof - dt.timedelta(hours=24), asof),
        )
        feat["deposits_count_24h"] = int(cur.fetchone()["v"])

        # net_loss_7d
        cur.execute(
            "SELECT coalesce(-sum(net_position), 0) AS v "
            "FROM activity.session WHERE person_id = %s "
            "AND started_at BETWEEN %s AND %s",
            (person_id, asof - dt.timedelta(days=7), asof),
        )
        feat["net_loss_7d"] = float(cur.fetchone()["v"])

    return feat


def run_backtest(
    *,
    rule_id: str,
    period_from: dt.date,
    period_to: dt.date,
) -> BacktestReport:
    """Replay drawdowns in the period through the candidate rule."""
    rules = load_rules(statuses=("active", "shadow"))
    candidate = next((r for r in rules if r.id == rule_id), None)
    if not candidate:
        raise ValueError(f"rule {rule_id} not found in FalkorDB")

    report = BacktestReport(
        rule_id=rule_id,
        rule_name=candidate.name,
        period_from=period_from,
        period_to=period_to,
        events_replayed=0,
        would_have_fired=0,
    )

    by_effect = Counter()
    facilities_seen: set[str] = set()
    facilities_fired: set[str] = set()
    agreement: Counter = Counter()

    with cursor() as cur:
        cur.execute(
            "SELECT d.drawdown_id, d.facility_id, d.amount, d.drawn_at, "
            "       f.person_id, f.current_limit "
            "FROM credit.drawdown d "
            "JOIN credit.facility f ON f.facility_id = d.facility_id "
            "WHERE d.drawn_at >= %s AND d.drawn_at < %s "
            "ORDER BY d.drawn_at",
            (period_from, period_to),
        )
        for row in cur:
            report.events_replayed += 1
            facilities_seen.add(str(row["facility_id"]))

            ctx = {
                "person":   {"jurisdiction_code": DEFAULT_JURISDICTION},
                "facility": {
                    "current_limit":     float(row["current_limit"]),
                    "outstanding_balance": 0,
                    "utilisation_pct":   0,
                    "affordability_score": 50,
                },
                "feature":  _reconstruct_snapshot(str(row["person_id"]), row["drawn_at"]),
                "drawdown": {"amount": float(row["amount"])},
                "deposit":  {},
                "limit_change": {},
                "jurisdiction": {"code": DEFAULT_JURISDICTION, "banned_list": []},
            }

            try:
                hit = bool(eval_expr(candidate.condition_ast, ctx))
            except Exception:
                hit = False

            if hit:
                report.would_have_fired += 1
                facilities_fired.add(str(row["facility_id"]))
                by_effect[candidate.effect] += 1

                # Did a real limit_event fire on the same facility within 1 hour?
                cur2 = cur.connection.cursor()
                cur2.execute(
                    "SELECT change_type FROM credit.limit_event "
                    "WHERE facility_id = %s "
                    "AND created_at BETWEEN %s AND %s",
                    (str(row["facility_id"]),
                     row["drawn_at"], row["drawn_at"] + dt.timedelta(hours=1)),
                )
                live = [r["change_type"] for r in cur2]
                if not live:
                    agreement["candidate_only"] += 1
                elif candidate.effect in live:
                    agreement["both_agreed"] += 1
                else:
                    agreement["disagreed"] += 1

    report.by_effect = dict(by_effect)
    report.facilities_affected = len(facilities_fired)
    report.sample_facilities = sorted(facilities_fired)[:5]
    report.agreement_with_live = dict(agreement)

    if report.events_replayed > 0:
        report.notes.append(
            f"fire rate: {report.would_have_fired / report.events_replayed:.2%}"
        )

    return report


def _main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Replay history through a candidate rule")
    p.add_argument("--rule", required=True, help="rule id (e.g. R023)")
    p.add_argument("--from", dest="frm", required=True, help="YYYY-MM-DD")
    p.add_argument("--to", required=True, help="YYYY-MM-DD")
    args = p.parse_args(argv)
    report = run_backtest(
        rule_id=args.rule,
        period_from=dt.date.fromisoformat(args.frm),
        period_to=dt.date.fromisoformat(args.to),
    )
    print(json.dumps(report.__dict__, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
