-- P0-4 — ref.operator_contracts (Spec §3.8 T_REF_OPERATOR_CONTRACTS).
-- Slowly-changing dimension: one row per (operator, term_type, validity
-- window). Partial UNIQUE index enforces at most one active row per
-- (operator, term_type) at any moment.

DO $$ BEGIN
  CREATE TYPE ref.contract_term_type_t AS ENUM (
    'revenue_share',
    'exclusivity',
    'jurisdiction_overlay',
    'per_operator_limit',
    'allowed_products',
    'sla_target',
    'notice_period_days'
  );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS ref.operator_contracts (
  contract_term_id  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  operator_id       UUID NOT NULL REFERENCES platform.operator(operator_id),
  term_type         ref.contract_term_type_t NOT NULL,
  term_value        JSONB NOT NULL,
  citation          TEXT,
  effective_from    TIMESTAMPTZ NOT NULL DEFAULT now(),
  effective_to      TIMESTAMPTZ,
  created_by        TEXT NOT NULL,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uniq_operator_contracts_active
  ON ref.operator_contracts (operator_id, term_type)
  WHERE effective_to IS NULL;

COMMENT ON TABLE ref.operator_contracts IS
  'Per-operator contractual terms — slowly-changing dimension. '
  'Spec §3.8 (T_REF_OPERATOR_CONTRACTS). One row per (operator, term_type, '
  'validity window). At most one active row per (operator, term_type).';