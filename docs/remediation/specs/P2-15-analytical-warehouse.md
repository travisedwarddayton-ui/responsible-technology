---
spec_id: P2-15
gap_section: "SQ1: analytical warehouse (Postgres + ClickHouse / BigQuery)"
priority: P2
item_type: infra_change
affected_files:
  - docs/decisions.md   # ADR
affected_tests: []
blocked_by:
  - P2-13               # outbox is the CDC source
---

# P2-15 — Analytical warehouse decision (SQ1)

## Problem

Spec §9 SQ1 is "Database choice — PostgreSQL transactional + ClickHouse
or BigQuery analytical?". Recommendation in the spec: Postgres + Kafka
+ Flink + ClickHouse. Status: open. Implementation has neither
analytical engine nor a stream processor; cross-platform aggregation
(the marketing claim) has no SQL surface beyond hand-rolled queries on
the OLTP DB.

## Routing

`item_type: infra_change` — warehouse choice is a multi-quarter
commitment. Routes to human_review. The decision options:

| Option | Pros | Cons | Total cost incl. ETL |
|---|---|---|---|
| **ClickHouse Cloud** | Sub-second analytical queries; spec-recommended; mature open-core | New ops surface; ETL pipeline to build | $$ |
| **BigQuery** | Fully managed; no ops; on-demand pricing | Vendor lock-in; per-query cost can spike | $$$ |
| **Redshift** | AWS-native; matches P2-14 cloud | Slower than CH; managed but heavy | $$ |
| **Snowflake** | Best UX; separation of storage/compute | Most expensive; brand-name premium | $$$$ |
| **Postgres + Citus / Timescale** | Stay in-stack; no new engine to learn | Hits scale limits earlier | $ |

**Recommendation:** ClickHouse Cloud — matches spec, sub-second queries
on the aggregation surface (cross-operator dashboards), open-source
escape hatch.

## Engineering (once decided)

### Phase A — CDC pipeline

Source: the P2-13 outbox table (or broker topics, after P2-13 lands).
Pipeline: Debezium-style CDC OR direct outbox replay → warehouse load.
This is why **P2-15 is blocked_by P2-13**.

### Phase B — Schema

Warehouse schema is denormalised: one wide table per analytical
question. Examples:
- `analytics.bet_aggregates_per_person_per_day` — for harm-signal
  feature backfills + operator reporting.
- `analytics.credit_facility_lifetime` — for portfolio analysis.
- `analytics.operator_revenue_share_monthly` — for the
  `ref.operator_contracts.revenue_share` term evaluation.

### Phase C — BI tooling

Metabase or Superset on top of the warehouse. Operator-facing
dashboards (aggregation, the marketing claim's substance) read from
warehouse, not OLTP.

## Acceptance criteria

For the human reviewer:

1. Cost model + 12-month projection.
2. Latency SLA on the analytical surface (e.g., 95% queries < 2s).
3. Data freshness SLA (e.g., warehouse lag < 5min for the last hour
   of activity).
4. Privacy: warehouse inherits the `compliance.processing_basis`
   catalogue + RLS posture from P1-12. Per-purpose column masking
   becomes more important when analysts are added.

## Invariants

- I1. OLTP write path is unaffected by the warehouse pipeline.
  Warehouse outages do not block production.
- I2. PII columns in OLTP (national_id, document_number) are NOT
  replicated to the warehouse — only their hashes are.

## Tests

Schema-level integration tests in the warehouse stack; out of scope
here.

## Rollback

Each phase independent. Phase A (CDC) is the hardest to roll back if
warehouse-side state is consumed by downstream dashboards.

## Risks

- **R1.** Vendor lock-in (BigQuery, Snowflake) makes future migration
  expensive. ClickHouse / Postgres options keep optionality.
- **R2.** Latency expectations: marketing implies "real-time" — the
  warehouse is near-real-time, not real-time. Decisioning stays on
  OLTP.
- **R3.** Cross-jurisdiction data residency (P2-16) may forbid global
  warehouse; require regional shards. Decide after P2-16.
