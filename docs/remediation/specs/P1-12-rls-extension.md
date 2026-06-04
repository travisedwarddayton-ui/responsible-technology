---
spec_id: P1-12
gap_section: "P-2: extend RLS to wallet.*, activity.*, rg.* boundaries"
priority: P1
item_type: schema_migration
affected_files:
  - src/vm/db/schema.sql
  - scripts/migrations/   # new migration file
  - src/vm/compliance/purpose.py
affected_tests:
  - tests/test_purpose_rls.py
  - tests/test_rls_wallet_activity_rg.py   # NEW
blocked_by: []
---

# P1-12 — Row-Level Security across wallet/activity/rg boundaries

## Problem

P2 ("Purpose Binding") in the spec demands: "Marketing pipelines cannot
read identity.document. Underwriting pipelines cannot read
marketing.engagement. Row-level security in the warehouse + column
masking enforce this. Welfare data (rg.*) is its own security
boundary."

Current state: RLS exists only on `identity.person`. `wallet.*`,
`activity.*`, and `rg.*` are wide open to any role that can connect.

## Schema design

Use the existing `vm.purpose` session-variable pattern from
`vm.compliance.purpose.with_purpose()`. Per-table policies declare
which purposes can read.

```sql
-- wallet.* — financial; readable by:
--   wager_execution, settlement_reconciliation, audit_replay
ALTER TABLE wallet.account ENABLE ROW LEVEL SECURITY;
CREATE POLICY wallet_account_read ON wallet.account
  FOR SELECT
  USING (current_setting('vm.purpose', true) IN (
    'wager_execution','settlement_reconciliation','audit_replay'));

-- activity.* — behavior; readable by:
--   wager_execution, responsible_gaming_intervention,
--   regulatory_reporting, audit_replay, fraud_prevention
-- (matches the compliance.processing_basis catalog)

-- rg.* — welfare; readable by:
--   responsible_gaming_intervention, regulatory_reporting, audit_replay
--   (NOT readable by wager_execution → enforces "welfare pre-empts commerce"
--    at the data layer)
```

Full migration covers: wallet.account, wallet.ledger_entry, wallet.hold,
activity.bet, activity.deposit, activity.withdrawal, activity.session,
rg.player_limits, rg.self_exclusion, rg.affordability_assessment,
rg.harm_signal.

## Change-list

### Edit 1 — new `scripts/migrations/00N_rls_wallet_activity_rg.sql`

The DDL above for all 11 tables. Each gets `ENABLE ROW LEVEL SECURITY`
+ a per-purpose policy. Idempotent (`CREATE POLICY IF NOT EXISTS`
where supported; otherwise wrap in DO block + duplicate_object catch).

### Edit 2 — `src/vm/db/schema.sql`

Mirror the migration into the canonical schema file so
`test_migration_drift.py` continues to pass.

### Edit 3 — `src/vm/compliance/purpose.py`

Expand the `with_purpose()` context manager to enforce the purpose-set
typed correctly. Currently it just sets the session var; add validation
against `compliance.processing_basis` so an unknown purpose raises
immediately rather than silently denying all reads.

## Acceptance criteria

1. `SELECT * FROM wallet.account` without `vm.purpose` set returns 0
   rows (RLS bite).
2. `SET vm.purpose = 'wager_execution'; SELECT * FROM wallet.account`
   returns rows.
3. `SET vm.purpose = 'marketing'; SELECT * FROM wallet.account`
   returns 0 rows (purpose not in policy).
4. `SET vm.purpose = 'wager_execution'; SELECT * FROM rg.harm_signal`
   returns 0 rows (welfare boundary).
5. `SET vm.purpose = 'responsible_gaming_intervention'; SELECT * FROM rg.harm_signal`
   returns rows.
6. `with_purpose('unknown_purpose')` raises `UnknownPurposeError`
   instead of silent zero-row reads.

## Invariants

- I1. `tests/test_purpose_rls.py` continues to pass (identity.person
  policy unchanged).
- I2. All hot-path queries in the existing code use `with_purpose()`
  context. Audit by grepping for table names; any unprotected SELECT
  is a bug to file.
- I3. `vm_app` role (production) is NOSUPERUSER + NOBYPASSRLS so the
  policies bite. The `vm_su` role used by migrations stays
  SUPERUSER + BYPASSRLS for ops work.

## New tests

`tests/test_rls_wallet_activity_rg.py` — one parametrised test per
(table, purpose) pair from `processing_basis.yaml`.

## Rollback

`scripts/migrations/00N_down_rls_wallet_activity_rg.sql` — drops
policies, disables RLS. Schema migration is reversible; data is not
touched.

## Risks

- **R1.** Code paths that SELECT from `wallet.*` / `activity.*` /
  `rg.*` without setting `vm.purpose` will silently return 0 rows.
  Mitigation: `with_purpose()` validation catches the most common
  case; staging exercise + integration test before production.
- **R2.** Connection pooling: `SET vm.purpose` is session-scoped.
  pgbouncer in transaction-mode resets it. Use `SET LOCAL vm.purpose`
  inside a transaction OR statement-mode pgbouncer. Document in ADR.
- **R3.** RLS performance — policies add per-row checks. Benchmark on
  the hottest query (`/authorise` `_facility_for`) before merge.
