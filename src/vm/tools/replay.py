"""Spec §6.4 — decision replay.

Take a persisted credit.limit_event row, re-evaluate every rule against the
feature_snapshot stored at decision time, and compare:

  * Does the same set of rules fire?
  * Does _resolve_winner pick the same rule_id?
  * Did any new rules start firing (drift_in)?
  * Did any rules stop firing (drift_out)?

Replay uses *current* rule definitions — by design. The point is to catch
the case where a rule change quietly invalidates a historical decision so
auditors can flag it. (Point-in-time rule snapshots would require versioned
rule storage, which is a separate spec line item.)

Usage:
  python -m vm.tools.replay <limit_event_id>
  python -m vm.tools.replay --latest
  python -m vm.tools.replay --facility <facility_id> --limit 5

Programmatic: `replay_event(limit_event_id) -> ReplayResult`.
"""
from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from vm.db import cursor
from vm.evaluator.engine import RuleFiring, _resolve_winner
from vm.evaluator.loader import load_rules
from vm.rules.dsl import eval_expr


@dataclass
class ReplayResult:
    limit_event_id: str
    facility_id: str
    effective_at: str
    original_winner: str | None
    original_contributors: list[str]
    replayed_winner: str | None
    replayed_contributors: list[str]
    drift_in: list[str]   # rules that fire today but didn't originally
    drift_out: list[str]  # rules that fired originally but don't today
    winner_match: bool
    contributor_match: bool
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.winner_match and self.contributor_match

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _load_person(person_id: str) -> dict[str, Any]:
    """Same shape as Evaluator._load_person — duplicated here so replay
    has zero side-effects on the live evaluator instance."""
    from vm.compliance import with_purpose
    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        cur.execute(
            "SELECT person_id, jurisdiction_code, kyc_status, kyc_tier, "
            "       kyc_expires_at, pep_flag, sanctions_flag, "
            "       self_excluded_until, screening_pgsi_score, "
            "       screening_sogs_score, safeguarding_alert, "
            "       self_disclosed_financial_concern, "
            "       extract(year from age(date_of_birth))::int AS age "
            "FROM identity.person WHERE person_id = %s",
            (person_id,),
        )
        return dict(cur.fetchone() or {})


def _load_facility_person(facility_id: str) -> tuple[dict[str, Any], str]:
    with cursor() as cur:
        cur.execute(
            "SELECT facility_id, person_id, status, currency, "
            "       origination_limit, current_limit, available_credit, "
            "       outstanding_balance, utilisation_pct, apr, "
            "       affordability_score "
            "FROM credit.facility WHERE facility_id = %s",
            (facility_id,),
        )
        row = cur.fetchone()
    if not row:
        raise ValueError(f"facility {facility_id} not found")
    return dict(row), str(row["person_id"])


def replay_event(limit_event_id: str | UUID) -> ReplayResult:
    """Replay one historical decision against current rule definitions."""
    eid = str(limit_event_id)
    with cursor() as cur:
        cur.execute(
            "SELECT event_id, facility_id, rule_id, contributing_rules, "
            "       feature_snapshot, effective_at "
            "FROM credit.limit_event WHERE event_id = %s",
            (eid,),
        )
        event = cur.fetchone()
    if not event:
        raise ValueError(f"limit_event {eid} not found")

    facility, person_id = _load_facility_person(str(event["facility_id"]))
    person = _load_person(person_id)
    feat = event["feature_snapshot"] or {}
    contributing = event["contributing_rules"] or []
    original_contributors = sorted(c["id"] for c in contributing if "id" in c)

    notes: list[str] = []
    if not feat:
        notes.append(
            "feature_snapshot was empty — replay can only verify "
            "winner-resolution against persisted contributors."
        )

    # Build the same ctx shape the live evaluator builds, but seeded from the
    # persisted snapshot rather than a fresh feature pull.
    ctx = {
        "person":       person,
        "facility":     facility,
        "feature":      feat,
        "drawdown":     {},
        "deposit":      {},
        "limit_change": {},
        "jurisdiction": {
            "code": person.get("jurisdiction_code") or DEFAULT_JURISDICTION,
            "banned_list": [],
        },
    }

    rules = load_rules(statuses=("active", "shadow"))
    if not rules:
        raise RuntimeError("no rules loaded from FalkorDB — bootstrap first")

    active_firings: list[RuleFiring] = []
    for r in rules:
        if r.status != "active":
            continue
        # Scope filter (same logic as Evaluator._scope_matches)
        if r.governed_by and ctx["jurisdiction"]["code"] not in r.governed_by:
            continue
        try:
            hit = bool(eval_expr(r.condition_ast, ctx))
        except Exception:
            hit = False
        if not hit:
            continue
        active_firings.append(RuleFiring(
            rule_id=r.id, rule_name=r.name, rule_version=r.version,
            tier=r.tier, effect=r.effect, priority=r.priority,
            status=r.status,
            reason_code=r.carries[0] if r.carries else None,
            cites=r.cites,
            threshold_provenance=r.threshold_provenance,
            feature_snapshot={},
        ))

    replayed_contributors = sorted(f.rule_id for f in active_firings)
    replayed_winner_firing = _resolve_winner(active_firings)
    replayed_winner = replayed_winner_firing.rule_id if replayed_winner_firing else None

    drift_in = sorted(set(replayed_contributors) - set(original_contributors))
    drift_out = sorted(set(original_contributors) - set(replayed_contributors))

    return ReplayResult(
        limit_event_id=eid,
        facility_id=str(event["facility_id"]),
        effective_at=event["effective_at"].isoformat(),
        original_winner=event["rule_id"],
        original_contributors=original_contributors,
        replayed_winner=replayed_winner,
        replayed_contributors=replayed_contributors,
        drift_in=drift_in,
        drift_out=drift_out,
        winner_match=(replayed_winner == event["rule_id"]),
        contributor_match=(not drift_in and not drift_out),
        notes=notes,
    )


def replay_latest(*, facility_id: str | None = None, limit: int = 1) -> list[ReplayResult]:
    sql = "SELECT event_id FROM credit.limit_event"
    params: list[Any] = []
    if facility_id:
        sql += " WHERE facility_id = %s"
        params.append(facility_id)
    sql += " ORDER BY effective_at DESC LIMIT %s"
    params.append(limit)
    with cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [replay_event(r["event_id"]) for r in rows]


def _print_human(r: ReplayResult) -> None:
    glyph = "✓" if r.ok else "✗"
    print(f"\n{glyph} replay {r.limit_event_id}  (effective {r.effective_at})")
    print(f"   facility:    {r.facility_id}")
    print(f"   winner:      original={r.original_winner}  replayed={r.replayed_winner}  "
          f"match={r.winner_match}")
    print(f"   contributors: {len(r.original_contributors)} → {len(r.replayed_contributors)}  "
          f"match={r.contributor_match}")
    if r.drift_in:
        print(f"   drift_in:    {r.drift_in}")
    if r.drift_out:
        print(f"   drift_out:   {r.drift_out}")
    for n in r.notes:
        print(f"   note:        {n}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="vm.tools.replay")
    p.add_argument("event_id", nargs="?", help="limit_event_id (UUID)")
    p.add_argument("--latest", action="store_true", help="replay latest event")
    p.add_argument("--facility", help="restrict --latest to one facility")
    p.add_argument("--limit", type=int, default=1, help="how many --latest events")
    p.add_argument("--json", action="store_true", help="emit JSON instead of human text")
    args = p.parse_args(argv)

    if args.event_id:
        results = [replay_event(args.event_id)]
    elif args.latest:
        results = replay_latest(facility_id=args.facility, limit=args.limit)
    else:
        p.error("pass an event_id or --latest")
        return 2

    if not results:
        print("no events found", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps([r.to_dict() for r in results], default=str, indent=2))
    else:
        for r in results:
            _print_human(r)

    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
