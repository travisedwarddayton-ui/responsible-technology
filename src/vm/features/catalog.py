"""Catalog of features the rules engine can read.

Each feature has:
  - name        — `feature.X` referenced in condition_dsl
  - sql         — Postgres query that computes the value (one row, one number)
  - refresh_on  — set of NOTIFY channels that should re-compute this feature
  - ttl_s       — DragonflyDB TTL (0 = never expire; refresh-on-event)
  - description — for docs + recall

This is the v1 catalog. New features are added here, then rules can READ
them via `feature.<name>` in their condition_dsl. CI verifies every
feature.X referenced by any rule has a corresponding entry here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Set


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    sql: str                                # parameterised on %(person_id)s
    refresh_on: frozenset[str] = field(default_factory=frozenset)
    ttl_s: int = 60
    description: str = ""


# ── Helpers (SQL fragments reused below) ────────────────────────────────

# All SQL takes one parameter: person_id (UUID). Result is one row, one column 'v'.

def _sql_window_sum(table: str, col: str, window: str) -> str:
    return (
        f"SELECT coalesce(sum({col}), 0) AS v "
        f"FROM {table} "
        f"WHERE person_id = %(person_id)s AND posted_at > now() - interval '{window}'"
    )

def _sql_window_count(table: str, where_extra: str = "", window: str = "24 hours",
                      ts_col: str = "posted_at") -> str:
    extra = f" AND {where_extra}" if where_extra else ""
    return (
        f"SELECT count(*) AS v "
        f"FROM {table} "
        f"WHERE person_id = %(person_id)s "
        f"AND {ts_col} > now() - interval '{window}'{extra}"
    )


FEATURE_CATALOG: dict[str, FeatureSpec] = {

    # ── Velocity / utilisation (operational) ──
    "drawdown_sum_24h": FeatureSpec(
        name="drawdown_sum_24h",
        sql=(
            "SELECT coalesce(sum(amount), 0) AS v FROM credit.drawdown d "
            "JOIN credit.facility f ON f.facility_id = d.facility_id "
            "WHERE f.person_id = %(person_id)s "
            "AND d.drawn_at > now() - interval '24 hours'"
        ),
        refresh_on=frozenset({"credit.drawdown"}),
        ttl_s=0,
        description="Sum of credit drawn in last 24h (used by R010 velocity_24h_cap).",
    ),

    # ── Depositing patterns (Playtech) ──
    "deposit_calendar_density_30d": FeatureSpec(
        name="deposit_calendar_density_30d",
        sql=(
            "SELECT (count(DISTINCT date_trunc('day', requested_at))::float / 30) AS v "
            "FROM activity.deposit "
            "WHERE person_id = %(person_id)s "
            "AND status = 'completed' "
            "AND requested_at > now() - interval '30 days'"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=3600,
    ),
    "deposits_count_24h": FeatureSpec(
        name="deposits_count_24h",
        sql=_sql_window_count(
            "activity.deposit", "status = 'completed'",
            "24 hours", "requested_at"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=60,
    ),
    "deposit_amount_increases_30d": FeatureSpec(
        name="deposit_amount_increases_30d",
        sql=(
            "WITH amts AS ("
            "  SELECT amount, requested_at, "
            "         lag(amount) OVER (ORDER BY requested_at) AS prev_amt "
            "  FROM activity.deposit "
            "  WHERE person_id = %(person_id)s AND status = 'completed' "
            "  AND requested_at > now() - interval '30 days') "
            "SELECT count(*) AS v FROM amts WHERE prev_amt IS NOT NULL AND amount > prev_amt"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=600,
    ),
    "deposit_within_15min_of_loss_count_7d": FeatureSpec(
        name="deposit_within_15min_of_loss_count_7d",
        sql=(
            "SELECT count(*) AS v FROM activity.deposit d "
            "WHERE d.person_id = %(person_id)s AND d.status = 'completed' "
            "AND d.requested_at > now() - interval '7 days' "
            "AND EXISTS ("
            "  SELECT 1 FROM activity.bet b "
            "  WHERE b.person_id = d.person_id AND b.status = 'lost' "
            "  AND b.settled_at BETWEEN d.requested_at - interval '15 minutes' AND d.requested_at"
            ")"
        ),
        refresh_on=frozenset({"activity.deposit", "activity.bet"}),
        ttl_s=300,
    ),
    "deposit_amount_p95_7d": FeatureSpec(
        name="deposit_amount_p95_7d",
        sql=(
            "SELECT coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY amount), 0) AS v "
            "FROM activity.deposit "
            "WHERE person_id = %(person_id)s AND status = 'completed' "
            "AND requested_at > now() - interval '7 days'"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=600,
    ),
    "deposit_amount_p95_90d": FeatureSpec(
        name="deposit_amount_p95_90d",
        sql=(
            "SELECT coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY amount), 0) AS v "
            "FROM activity.deposit "
            "WHERE person_id = %(person_id)s AND status = 'completed' "
            "AND requested_at > now() - interval '90 days'"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=3600,
    ),
    "deposit_count_trend_4w": FeatureSpec(
        name="deposit_count_trend_4w",
        sql=(
            "WITH wks AS ("
            "  SELECT date_trunc('week', requested_at) AS wk, count(*)::float AS n "
            "  FROM activity.deposit "
            "  WHERE person_id = %(person_id)s AND status = 'completed' "
            "  AND requested_at > now() - interval '4 weeks' "
            "  GROUP BY 1) "
            "SELECT coalesce(regr_slope(n, extract(epoch from wk)/604800), 0) AS v "
            "FROM wks"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=3600,
    ),

    # ── Frequency of play (Playtech) ──
    "play_sessions_count_7d": FeatureSpec(
        name="play_sessions_count_7d",
        sql=_sql_window_count("activity.session", "", "7 days", "started_at"),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=300,
    ),
    "play_sessions_count_30d": FeatureSpec(
        name="play_sessions_count_30d",
        sql=_sql_window_count("activity.session", "", "30 days", "started_at"),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=3600,
    ),
    "play_sessions_count_p95_cohort": FeatureSpec(
        name="play_sessions_count_p95_cohort",
        sql=(
            "SELECT coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY n), 0) AS v "
            "FROM (SELECT count(*) AS n FROM activity.session "
            "      WHERE started_at > now() - interval '7 days' "
            "      GROUP BY person_id) c"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=86400,  # cohort stat — refresh daily
    ),
    "active_days_30d": FeatureSpec(
        name="active_days_30d",
        sql=(
            "SELECT count(DISTINCT date_trunc('day', started_at)) AS v "
            "FROM activity.session "
            "WHERE person_id = %(person_id)s "
            "AND started_at > now() - interval '30 days'"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=3600,
    ),
    "play_frequency_trend_consistency_8w": FeatureSpec(
        name="play_frequency_trend_consistency_8w",
        sql=(
            "WITH wks AS ("
            "  SELECT date_trunc('week', started_at) AS wk, count(*)::float AS n "
            "  FROM activity.session "
            "  WHERE person_id = %(person_id)s "
            "  AND started_at > now() - interval '8 weeks' "
            "  GROUP BY 1) "
            "SELECT coalesce(corr(n, extract(epoch from wk)/604800), 0) AS v "
            "FROM wks"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=3600,
    ),
    "play_frequency_slope_8w": FeatureSpec(
        name="play_frequency_slope_8w",
        sql=(
            "WITH wks AS ("
            "  SELECT date_trunc('week', started_at) AS wk, count(*)::float AS n "
            "  FROM activity.session "
            "  WHERE person_id = %(person_id)s "
            "  AND started_at > now() - interval '8 weeks' "
            "  GROUP BY 1) "
            "SELECT coalesce(regr_slope(n, extract(epoch from wk)/604800), 0) AS v "
            "FROM wks"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=3600,
    ),

    # ── Session time (Playtech) ──
    "avg_session_minutes_7d": FeatureSpec(
        name="avg_session_minutes_7d",
        sql=(
            "SELECT coalesce(avg(duration_seconds)/60.0, 0) AS v "
            "FROM activity.session "
            "WHERE person_id = %(person_id)s "
            "AND ended_at IS NOT NULL "
            "AND started_at > now() - interval '7 days'"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=600,
    ),
    "max_session_minutes_24h": FeatureSpec(
        name="max_session_minutes_24h",
        sql=(
            "SELECT coalesce(max(duration_seconds)/60.0, 0) AS v "
            "FROM activity.session "
            "WHERE person_id = %(person_id)s "
            "AND started_at > now() - interval '24 hours'"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=300,
    ),

    # ── Loss / chasing ──
    "net_loss_7d": FeatureSpec(
        name="net_loss_7d",
        sql=(
            "SELECT coalesce(-sum(net_position), 0) AS v "
            "FROM activity.session "
            "WHERE person_id = %(person_id)s "
            "AND started_at > now() - interval '7 days'"
        ),
        refresh_on=frozenset({"activity.session"}),
        ttl_s=600,
    ),
    "bet_size_increase_after_loss_count_7d": FeatureSpec(
        name="bet_size_increase_after_loss_count_7d",
        sql=(
            "WITH ordered AS ("
            "  SELECT stake, status, placed_at, "
            "         lag(stake) OVER (ORDER BY placed_at)  AS prev_stake, "
            "         lag(status) OVER (ORDER BY placed_at) AS prev_status "
            "  FROM activity.bet "
            "  WHERE person_id = %(person_id)s "
            "  AND placed_at > now() - interval '7 days') "
            "SELECT count(*) AS v FROM ordered "
            "WHERE prev_status = 'lost' AND stake > prev_stake"
        ),
        refresh_on=frozenset({"activity.bet"}),
        ttl_s=600,
    ),

    # ── RG-tool usage ──
    "limit_increase_requests_30d": FeatureSpec(
        name="limit_increase_requests_30d",
        sql=(
            "SELECT count(*) AS v FROM credit.limit_event "
            "WHERE facility_id IN ("
            "  SELECT facility_id FROM credit.facility WHERE person_id = %(person_id)s) "
            "AND change_type = 'increase' "
            "AND trigger_source = 'customer_request' "
            "AND created_at > now() - interval '30 days'"
        ),
        refresh_on=frozenset({"credit.limit_event"}),
        ttl_s=3600,
    ),
    "days_since_self_exclusion_lifted": FeatureSpec(
        name="days_since_self_exclusion_lifted",
        sql=(
            "SELECT coalesce(extract(day from now() - max(ends_at))::int, 9999) AS v "
            "FROM rg.self_exclusion "
            "WHERE person_id = %(person_id)s "
            "AND ends_at IS NOT NULL AND ends_at < now()"
        ),
        refresh_on=frozenset({"rg.self_exclusion"}),
        ttl_s=3600,
    ),
    "days_since_cooling_off_lifted": FeatureSpec(
        name="days_since_cooling_off_lifted",
        sql=(
            "SELECT coalesce(extract(day from now() - max(effective_to))::int, 9999) AS v "
            "FROM rg.player_limits "
            "WHERE person_id = %(person_id)s "
            "AND effective_to IS NOT NULL AND effective_to < now()"
        ),
        refresh_on=frozenset({"rg.player_limits"}),
        ttl_s=3600,
    ),

    # ── Bet patterns ──
    "bet_size_cv_7d": FeatureSpec(
        name="bet_size_cv_7d",
        sql=(
            "SELECT CASE WHEN avg(stake)=0 THEN 0 "
            "ELSE coalesce(stddev(stake)/avg(stake), 0) END AS v "
            "FROM activity.bet WHERE person_id = %(person_id)s "
            "AND placed_at > now() - interval '7 days'"
        ),
        refresh_on=frozenset({"activity.bet"}),
        ttl_s=600,
    ),
    "bet_amount_p95_7d": FeatureSpec(
        name="bet_amount_p95_7d",
        sql=(
            "SELECT coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY stake), 0) AS v "
            "FROM activity.bet WHERE person_id = %(person_id)s "
            "AND placed_at > now() - interval '7 days'"
        ),
        refresh_on=frozenset({"activity.bet"}),
        ttl_s=600,
    ),
    "bet_amount_p95_90d": FeatureSpec(
        name="bet_amount_p95_90d",
        sql=(
            "SELECT coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY stake), 0) AS v "
            "FROM activity.bet WHERE person_id = %(person_id)s "
            "AND placed_at > now() - interval '90 days'"
        ),
        refresh_on=frozenset({"activity.bet"}),
        ttl_s=3600,
    ),

    # ── Declines + night play (low weight signals) ──
    "declined_deposit_count_24h": FeatureSpec(
        name="declined_deposit_count_24h",
        sql=_sql_window_count(
            "activity.deposit", "status = 'declined'",
            "24 hours", "requested_at"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=300,
    ),
    "bets_during_1am_5am_pct_30d": FeatureSpec(
        name="bets_during_1am_5am_pct_30d",
        sql=(
            "SELECT CASE WHEN count(*)=0 THEN 0 "
            "ELSE count(*) FILTER (WHERE extract(hour from placed_at) BETWEEN 1 AND 4) "
            "     ::float / count(*) END AS v "
            "FROM activity.bet WHERE person_id = %(person_id)s "
            "AND placed_at > now() - interval '30 days'"
        ),
        refresh_on=frozenset({"activity.bet"}),
        ttl_s=3600,
    ),

    # ── Affordability ──
    "affordability_score_delta_30d": FeatureSpec(
        name="affordability_score_delta_30d",
        sql=(
            "WITH first AS ("
            "  SELECT affordability_score AS s FROM credit.facility "
            "  WHERE person_id = %(person_id)s "
            "  ORDER BY originated_at LIMIT 1), "
            "now_v AS ("
            "  SELECT affordability_score AS s FROM credit.facility "
            "  WHERE person_id = %(person_id)s "
            "  ORDER BY originated_at DESC LIMIT 1) "
            "SELECT (now_v.s - first.s) AS v FROM first, now_v"
        ),
        refresh_on=frozenset({"credit.facility"}),
        ttl_s=3600,
    ),

    # ── Concentration ──
    "share_of_drawdown_top_operator_30d": FeatureSpec(
        name="share_of_drawdown_top_operator_30d",
        sql=(
            "WITH per_op AS ("
            "  SELECT operator_id, sum(amount) AS s "
            "  FROM credit.drawdown d "
            "  JOIN credit.facility f ON f.facility_id = d.facility_id "
            "  WHERE f.person_id = %(person_id)s "
            "  AND d.drawn_at > now() - interval '30 days' "
            "  GROUP BY operator_id) "
            "SELECT CASE WHEN sum(s)=0 THEN 0 ELSE max(s)/sum(s) END AS v "
            "FROM per_op"
        ),
        refresh_on=frozenset({"credit.drawdown"}),
        ttl_s=3600,
    ),

    # ── AML / structuring ──
    "deposits_just_under_sar_count_7d": FeatureSpec(
        name="deposits_just_under_sar_count_7d",
        sql=_sql_window_count(
            "activity.deposit",
            "status = 'completed' AND amount BETWEEN 9000 AND 9999",
            "7 days", "requested_at"
        ),
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=600,
    ),
}


def all_feature_names() -> Set[str]:
    return set(FEATURE_CATALOG)


def features_to_refresh(channel: str) -> list[FeatureSpec]:
    return [f for f in FEATURE_CATALOG.values() if channel in f.refresh_on]
