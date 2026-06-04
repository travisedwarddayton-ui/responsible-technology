---
spec_id: P0-4
gap_section: "M-2: ref.operator_contracts table"
priority: P0
item_type: schema_migration
affected_files:
  - src/vm/db/schema.sql
  - scripts/migrations/   # new migration file
  - ontology/spec-requirements/_v1_spec_requirements.yaml   # update T_REF_OPERATOR_CONTRACTS to point at schema
affected_tests:
  - tests/test_migration_drift.py
  - tests/test_ref_operator_contracts.py   # NEW
blocked_by: []
---

# P0-4 — Create `ref.operator_contracts` table

## Problem

`T_REF_OPERATOR_CONTRACTS` is defined in `_v1_spec_requirements.yaml:491-496` and referenced in `docs/rules-engine-architecture.md:919` as a config table for per-operator contractual terms. **No `CREATE TABLE` exists in `schema.sql`.** This is the only spec §3 table not present in the database.

## Schema design

Per-operator contractual terms are slowly-changing dimension data: versioned with `effective_from` / `effective_to` per the §3.8 convention used by `ref.jurisdictions` and `ref.products`. Each row captures one contractual term type for one operator over one validity window. Multiple term types per operator are multiple rows.

```sql
DO $$ BEGIN
  CREATE TYPE ref.contract_term_type_t AS ENUM (
    'revenue_share',          -- % of GGR or NGR to RT
    'exclusivity',            -- single/multi-operator restriction
    'jurisdiction_overlay',   -- per-operator jurisdiction restrictions
    'per_operator_limit',     -- ceiling on credit per binding
    'allowed_products',       -- product whitelist for this operator
    'sla_target',             -- contractual uptime / latency
    'notice_period_days'      -- termination notice
  );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS ref.operator_contracts (
  contract_term_id  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  operator_id       UUID NOT NULL REFERENCES platform.operator(operator_id),
  term_type         ref.contract_term_type_t NOT NULL,
  term_value        JSONB NOT NULL,             -- shape varies by term_type
  citation          TEXT,                       -- contract section reference
  effective_from    TIMESTAMPTZ NOT NULL DEFAULT now(),
  effective_to      TIMESTAMPTZ,                -- NULL = current
  created_by        TEXT NOT NULL,              -- who authored
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_operator_contracts_op_active
  ON ref.operator_contracts (operator_id, term_type)
  WHERE effective_to IS NULL;

COMMENT ON TABLE ref.operator_contracts IS
  'Per-operator contractual terms — slowly-changing dimension. '
  'Spec §3.8 (T_REF_OPERATOR_CONTRACTS). One row per (operator, term_type, '
  'validity window). Multiple term_types per operator are multiple rows.';
```

## Change-list (file:line)

### Edit 1 — `src/vm/db/schema.sql`

Insert the DDL above into the §D8 Reference & Config section (around l.629-674 — after `ref.feature_flags`, before the `vm_meta` block).

### Edit 2 — new migration `scripts/migrations/006_ref_operator_contracts.sql`

Same DDL, idempotent (`CREATE TYPE` wrapped in DO block; `CREATE TABLE IF NOT EXISTS`; `CREATE INDEX IF NOT EXISTS`). Numbered after the current head; check `scripts/migrations/` for the latest number before assigning.

### Edit 3 — `ontology/spec-requirements/_v1_spec_requirements.yaml:491-496`

```diff
   - id: T_REF_OPERATOR_CONTRACTS
     table_name: ref.operator_contracts
     domain_id: D8
     realises_concept: null
     spec_section: "§3.8"
     summary: Per-operator contractual terms, versioned.
+    implementation_status: implemented
+    implementation_path: src/vm/db/schema.sql (D8 block)
```

### Edit 4 — `scripts/bootstrap.py` (if it includes ref-table seeding)

Check `bootstrap.py` for any existing operator-contract seed data. If the bootstrap currently seeds `platform.operator`, add a corresponding stub row in `ref.operator_contracts` for each seeded operator so demo flows have something to read.

## Acceptance criteria

1. `make reset && make up` runs to completion; `ref.operator_contracts` table exists.
2. Running the migration twice in a row is a no-op (idempotency).
3. `INSERT INTO ref.operator_contracts (operator_id, term_type, term_value, created_by) VALUES (...)` succeeds for an existing `platform.operator.operator_id`.
4. `INSERT` fails (FK violation) for an unknown `operator_id`.
5. Active-term query `SELECT * FROM ref.operator_contracts WHERE operator_id = ? AND effective_to IS NULL` returns the currently-active row per (operator, term_type).
6. `tests/test_migration_drift.py` continues to pass; the schema-vs-migration parity assertion holds.

## Invariants

- I1. Existing tables in `ref.*` schema are unchanged: `ref.jurisdictions`, `ref.currencies`, `ref.products`, `ref.feature_flags`. Their columns and constraints are not touched.
- I2. The `platform.operator` table is unchanged; this migration only adds a child table referencing it.
- I3. `vm_meta.schema_version` is bumped by one in the migration.

## New tests

`tests/test_ref_operator_contracts.py`:

```python
def test_create_and_query_active_term():
    # Insert a revenue_share term for the demo operator
    # Query active term; assert one row
    # Insert a second revenue_share term with effective_from=now
    # Update prior term effective_to=now
    # Query active; assert exactly the newer row
    ...

def test_fk_violation_rejects_unknown_operator():
    # Insert with random UUID operator_id; assert FK violation
    ...

def test_term_value_jsonb_round_trip():
    # Insert {"pct": 0.04, "tier": "first_10m_agr"} for revenue_share
    # Read back; assert jsonb equality
    ...
```

## Rollback

```sql
DROP TABLE IF EXISTS ref.operator_contracts;
DROP TYPE  IF EXISTS ref.contract_term_type_t;
```

Migrations directory gets a `down/` script alongside the `up/` file.

## Risks

- **R1.** `JSONB term_value` is a generic container. Without per-`term_type` JSON-schema validation, garbage can be inserted. Mitigation: add a `CHECK` constraint OR rely on application-side validation in a future tools module. Acceptable for v1.
- **R2.** Slowly-changing dimension overlap: nothing prevents two active rows for the same (operator, term_type). Mitigation: partial unique index `UNIQUE (operator_id, term_type) WHERE effective_to IS NULL` — add this in v1 for safety.

Updated DDL with the partial unique:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uniq_operator_contracts_active
  ON ref.operator_contracts (operator_id, term_type)
  WHERE effective_to IS NULL;
```

(Supersedes the earlier idx_operator_contracts_op_active.)
