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

    # ═══════════════════════════════════════════════════════════════════
    # Puerto Rico — Act 81-2019 / Reg 9316  (vm.workflows.pr_readiness D5)
    # The features the US-PR rule bundle READS. Entries computable from
    # existing tables carry real SQL; the rest are SAFE-DEFAULT stubs that
    # return a NON-firing value (false / 0) and are annotated with the
    # external feed (D6/D7), data model (D8), schema, or event-context still
    # required. Stubs keep the projector error-free; the unbacked Tier-1
    # blocks therefore fail-OPEN until their source is wired — the honest
    # state, surfaced rather than hidden.  _PR_STUB = "SELECT <default> AS v".
    # ═══════════════════════════════════════════════════════════════════

    # ── Exclusion lists (Reg 9316 §7.7(E)) — external PRGC feed, 72h sync ──
    "is_pr_on_voluntary_exclusion_list": FeatureSpec(
        name="is_pr_on_voluntary_exclusion_list",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB(D6) — PRGC Voluntary Exclusion List membership; needs the 72h-cadence PRGC feed. Reg 9316 §7.7(E).",
    ),
    "is_pr_on_involuntary_exclusion_list": FeatureSpec(
        name="is_pr_on_involuntary_exclusion_list",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB(D6) — PRGC Involuntary Exclusion List (incl. OFAC SDN cross-link); needs PRGC + OFAC feeds. Reg 9316 §7.7(E).",
    ),

    # ── Self-exclusion / timeout (Reg 9316 §7.7(C)) ──
    "is_pr_self_excluded": FeatureSpec(
        name="is_pr_self_excluded",
        sql=(
            "SELECT EXISTS(SELECT 1 FROM rg.self_exclusion "
            "WHERE person_id = %(person_id)s "
            "AND (ends_at IS NULL OR ends_at > now())) AS v"
        ),
        refresh_on=frozenset({"rg.self_exclusion"}),
        ttl_s=0,
        description="Active operator-recorded self-exclusion (1y/3y/5y/life). Reg 9316 §7.7(C).",
    ),
    "is_pr_in_active_timeout": FeatureSpec(
        name="is_pr_in_active_timeout",
        sql="SELECT false AS v",  # STUB
        refresh_on=frozenset({"rg.self_exclusion"}),
        ttl_s=0,
        description="STUB — needs the ≥72h irrevocable 'timeout' record modeled (e.g. rg.self_exclusion.kind='timeout'). Reg 9316 §7.7(C)(1).",
    ),
    "is_pr_new_account_during_self_exclusion": FeatureSpec(
        name="is_pr_new_account_during_self_exclusion",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB — needs account-creation-vs-self-exclusion detection (identity dedupe). Reg 9316 §7.7(C)(4).",
    ),
    "is_pr_pending_wagers_at_self_exclusion": FeatureSpec(
        name="is_pr_pending_wagers_at_self_exclusion",
        sql=(
            "SELECT (EXISTS(SELECT 1 FROM rg.self_exclusion "
            "  WHERE person_id = %(person_id)s "
            "  AND (ends_at IS NULL OR ends_at > now())) "
            " AND EXISTS(SELECT 1 FROM activity.bet "
            "  WHERE person_id = %(person_id)s AND status = 'pending')) AS v"
        ),
        refresh_on=frozenset({"rg.self_exclusion", "activity.bet"}),
        ttl_s=60,
        description="Self-excluded AND has an open/pending wager → internal-controls handling. Reg 9316 §7.7(C)(3).",
    ),

    # ── KYC / one-account (Reg 9316 §7.1, §7.2) ──
    "is_pr_kyc_unverified_past_grace": FeatureSpec(
        name="is_pr_kyc_unverified_past_grace",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB — needs KYC-failed + 10-day additional-info grace timer (identity.person.kyc_status + created_at). Reg 9316 §7.1(C).",
    ),
    "is_pr_second_account_attempt_per_portal": FeatureSpec(
        name="is_pr_second_account_attempt_per_portal",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB — needs per-portal account-dedup signal (proxy/duplicate detection). Reg 9316 §7.2.",
    ),

    # ── Self-imposed limits (Reg 9316 §7.7(A)) ──
    "is_pr_self_limit_weaker_than_imposed": FeatureSpec(
        name="is_pr_self_limit_weaker_than_imposed",
        sql="SELECT false AS v",  # STUB
        refresh_on=frozenset({"rg.player_limits"}),
        ttl_s=0,
        description="STUB — needs self-limit vs operator/Commission-imposed-limit comparison. Reg 9316 §7.7(A)(3).",
    ),
    "is_pr_wager_exceeds_active_self_limit": FeatureSpec(
        name="is_pr_wager_exceeds_active_self_limit",
        sql="SELECT false AS v",  # STUB
        refresh_on=frozenset({"rg.player_limits"}),
        ttl_s=0,
        description="STUB(event-ctx) — in-flight wager vs active deposit/single/total self-limit; evaluated at auth time. Reg 9316 §7.7(A)(4).",
    ),
    "is_pr_self_limit_severity_reduction_in_period": FeatureSpec(
        name="is_pr_self_limit_severity_reduction_in_period",
        sql="SELECT false AS v",  # STUB
        refresh_on=frozenset({"rg.player_limits"}),
        ttl_s=0,
        description="STUB — needs self-limit change-log with severity ratchet (decreases deferred to period end). Reg 9316 §7.7(A)(5).",
    ),

    # ── Credit-funding prohibition (Reg 9316 §6.3(D)) — gated on D10 legal ──
    "is_pr_funding_from_extended_credit": FeatureSpec(
        name="is_pr_funding_from_extended_credit",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB(D10) — wager funded by operator-extended credit. MUST distinguish operator/affiliate credit (prohibited) from independent-issuer credit (the VM model). Pending §6.3(D) legal ruling.",
    ),
    "is_pr_deposit_from_operator_affiliated_credit": FeatureSpec(
        name="is_pr_deposit_from_operator_affiliated_credit",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB(D10) — deposit traceable to operator-affiliate/agent credit. Pending §6.3(D) classification of funding sources.",
    ),

    # ── Geolocation / balance / ACH / dormancy ──
    "is_pr_outside_territory": FeatureSpec(
        name="is_pr_outside_territory",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB(D7) — patron geolocation outside PR territorial bounds; needs gaming-grade geolocation provider on the auth path. Act 81-2019 Art. 2.3(7).",
    ),
    "is_pr_negative_balance_attempt": FeatureSpec(
        name="is_pr_negative_balance_attempt",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB(event-ctx) — wager/withdrawal that would overdraw the account; evaluated at auth time vs live balance. Reg 9316 §7.5(E).",
    ),
    "pr_failed_ach_deposit_count_24h": FeatureSpec(
        name="pr_failed_ach_deposit_count_24h",
        sql="SELECT 0 AS v",  # STUB
        refresh_on=frozenset({"activity.deposit"}),
        ttl_s=300,
        description="STUB — failed ACH deposit attempts in 24h; needs activity.deposit.method='ach' + failed status. Reg 9316 §7.7(D)(1)(c).",
    ),
    "is_pr_account_eligible_for_dormant_closure": FeatureSpec(
        name="is_pr_account_eligible_for_dormant_closure",
        sql="SELECT false AS v",  # STUB
        ttl_s=0,
        description="STUB — dormant 3y (no login/wager/deposit/withdrawal) + 6mo further inactivity; needs unified last-activity incl. logins. Reg 9316 §7.6.",
    ),

    # ── Behavioural monitors (Act 2.3(12), Reg 9316 §6.3) ──
    "is_pr_loss_chasing_signal": FeatureSpec(
        name="is_pr_loss_chasing_signal",
        sql=(
            "WITH chase AS ("
            "  SELECT count(*) AS c FROM activity.deposit d "
            "  WHERE d.person_id = %(person_id)s AND d.status = 'completed' "
            "  AND d.requested_at > now() - interval '7 days' "
            "  AND EXISTS (SELECT 1 FROM activity.bet b "
            "    WHERE b.person_id = d.person_id AND b.status = 'lost' "
            "    AND b.settled_at BETWEEN d.requested_at - interval '15 minutes' AND d.requested_at)), "
            "inc AS ("
            "  SELECT count(*) AS c FROM ("
            "    SELECT stake, lag(stake)  OVER (ORDER BY placed_at) AS p, "
            "           lag(status) OVER (ORDER BY placed_at) AS ps "
            "    FROM activity.bet WHERE person_id = %(person_id)s "
            "    AND placed_at > now() - interval '7 days') o "
            "  WHERE o.ps = 'lost' AND o.stake > o.p) "
            "SELECT (chase.c >= 3 AND inc.c >= 2) AS v FROM chase, inc"
        ),
        refresh_on=frozenset({"activity.deposit", "activity.bet"}),
        ttl_s=300,
        description="3+ deposits within 15min of a loss (7d) AND 2+ post-loss bet-size increases. Reg 9316 §6.3(A) loss-chasing.",
    ),
    "pr_risk_pattern_score": FeatureSpec(
        name="pr_risk_pattern_score",
        sql="SELECT 0 AS v",  # STUB
        ttl_s=300,
        description="STUB(D8) — composite risk-pattern score [0,1] (loss-chase + velocity + session anomaly + capacity breach). Act 81-2019 Art. 2.3(12) patent-foundation; needs the scoring model.",
    ),
    "pr_wager_exceeds_financial_capacity": FeatureSpec(
        name="pr_wager_exceeds_financial_capacity",
        sql="SELECT false AS v",  # STUB
        ttl_s=300,
        description="STUB(D8) — wager vs income-derived capacity ceiling. Act 81-2019 Art. 2.3(12)/(7); needs the financial-capacity model.",
    ),

    # ── Compliance / product-telemetry monitors (Reg 9316 §6.3) ──
    "pr_player_protection_page_unreachable_24h": FeatureSpec(
        name="pr_player_protection_page_unreachable_24h",
        sql="SELECT false AS v",  # STUB
        ttl_s=300,
        description="STUB — player-protection external links unreachable 24h; needs link-health monitoring feed. Reg 9316 §6.3(E).",
    ),
    "pr_assmca_helpline_string_missing_session": FeatureSpec(
        name="pr_assmca_helpline_string_missing_session",
        sql="SELECT false AS v",  # STUB
        ttl_s=300,
        description="STUB — session missing the bilingual ASSMCA PAS-line (1-800-981-0023) disclosure; needs product-render telemetry. Reg 9316 §6.3(C).",
    ),
    "pr_induce_continue_count_30d": FeatureSpec(
        name="pr_induce_continue_count_30d",
        sql="SELECT 0 AS v",  # STUB
        ttl_s=3600,
        description="STUB — count of product comms inducing continuation after a session-end attempt; needs product-comms telemetry. Reg 9316 §6.3(A).",
    ),
}


def all_feature_names() -> Set[str]:
    return set(FEATURE_CATALOG)


def features_to_refresh(channel: str) -> list[FeatureSpec]:
    return [f for f in FEATURE_CATALOG.values() if channel in f.refresh_on]
