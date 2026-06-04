-- Virtual Marker™ — Postgres DDL
-- Source of truth: docs/rules-engine-architecture.md §1, PDF §3
-- Apply with: src/vm/db/postgres.py apply_schema()
-- Idempotent — every CREATE uses IF NOT EXISTS.

-- ─── Extensions ──────────────────────────────────────────────────────────
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ─── Schemas ─────────────────────────────────────────────────────────────
CREATE SCHEMA IF NOT EXISTS identity;
CREATE SCHEMA IF NOT EXISTS wallet;
CREATE SCHEMA IF NOT EXISTS credit;
CREATE SCHEMA IF NOT EXISTS platform;
CREATE SCHEMA IF NOT EXISTS activity;
CREATE SCHEMA IF NOT EXISTS rg;
CREATE SCHEMA IF NOT EXISTS audit;
CREATE SCHEMA IF NOT EXISTS compliance;
CREATE SCHEMA IF NOT EXISTS ref;
CREATE SCHEMA IF NOT EXISTS vm_meta;
CREATE SCHEMA IF NOT EXISTS vault;

-- ═════════════════════════════════════════════════════════════════════════
-- D1 · IDENTITY & KYC
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE identity.kyc_tier_t   AS ENUM ('tier_0','tier_1','tier_2','tier_3');
  CREATE TYPE identity.kyc_status_t AS ENUM ('pending','verified','rejected','expired');
  CREATE TYPE identity.risk_rating_t AS ENUM ('low','medium','high','prohibited');
  CREATE TYPE identity.doc_type_t   AS ENUM ('passport','drivers_licence','national_id','utility_bill');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS identity.person (
  person_id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  legal_first_name     TEXT NOT NULL,                 -- AES-256 at rest (column-level)
  legal_last_name      TEXT NOT NULL,
  date_of_birth        DATE NOT NULL,
  national_id_hash     TEXT NOT NULL,                 -- SHA-256 + salt; raw lives in HSM vault
  country_of_residence CHAR(2) NOT NULL,
  jurisdiction_code    TEXT NOT NULL,
  kyc_tier             identity.kyc_tier_t   NOT NULL DEFAULT 'tier_0',
  kyc_status           identity.kyc_status_t NOT NULL DEFAULT 'pending',
  kyc_verified_at      TIMESTAMPTZ,
  kyc_expires_at       TIMESTAMPTZ,
  pep_flag             BOOLEAN NOT NULL DEFAULT FALSE,
  sanctions_flag       BOOLEAN NOT NULL DEFAULT FALSE,
  risk_rating          identity.risk_rating_t NOT NULL DEFAULT 'low',
  self_excluded_until  TIMESTAMPTZ,                   -- denormalised for fast Tier-1 read
  screening_pgsi_score INT,
  screening_sogs_score INT,
  safeguarding_alert   BOOLEAN NOT NULL DEFAULT FALSE,
  self_disclosed_financial_concern BOOLEAN NOT NULL DEFAULT FALSE,
  -- Spec §6.1: lawful basis pinned at write-time. Default applies to new
  -- records originating from the KYC flow (legal obligation under AMLD).
  -- See compliance.processing_basis for the catalog this column references.
  lawful_basis         TEXT NOT NULL DEFAULT 'legal_obligation',
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_person_jurisdiction ON identity.person (jurisdiction_code);
CREATE INDEX IF NOT EXISTS idx_person_kyc_expires  ON identity.person (kyc_expires_at);
-- Backfill for pre-§6.1 rows (idempotent; only touches the legacy NULL state)
ALTER TABLE identity.person
  ADD COLUMN IF NOT EXISTS lawful_basis TEXT NOT NULL DEFAULT 'legal_obligation';

CREATE TABLE IF NOT EXISTS identity.document (
  document_id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id            UUID NOT NULL REFERENCES identity.person(person_id),
  document_type        identity.doc_type_t NOT NULL,
  document_country     CHAR(2) NOT NULL,
  document_number_hash TEXT NOT NULL,
  expiry_date          DATE,
  verification_provider TEXT,
  verification_score   DECIMAL(3,2) CHECK (verification_score BETWEEN 0 AND 1),
  liveness_passed      BOOLEAN,
  uploaded_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_document_person ON identity.document (person_id);

CREATE TABLE IF NOT EXISTS identity.device (
  device_id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id            UUID NOT NULL REFERENCES identity.person(person_id),
  device_fingerprint   TEXT NOT NULL,
  ip_address_hash      TEXT,
  geo_country          CHAR(2),
  user_agent           TEXT,
  first_seen_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  trust_score          DECIMAL(3,2) DEFAULT 0.5
);
CREATE INDEX IF NOT EXISTS idx_device_person ON identity.device (person_id);

-- ═════════════════════════════════════════════════════════════════════════
-- D2 · WALLET & LEDGER  (double-entry, append-only)
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE wallet.account_type_t  AS ENUM ('cash','credit','bonus','reserve','suspense');
  CREATE TYPE wallet.account_status_t AS ENUM ('active','frozen','closed');
  CREATE TYPE wallet.ledger_dir_t    AS ENUM ('debit','credit');
  CREATE TYPE wallet.entry_type_t    AS ENUM (
    'deposit','withdrawal','bet_stake','bet_payout',
    'credit_drawdown','credit_repayment','fee','adjustment','reversal');
  CREATE TYPE wallet.hold_reason_t   AS ENUM (
    'pending_bet','pending_withdrawal','risk_review','aml_review');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS wallet.account (
  account_id        UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id         UUID NOT NULL REFERENCES identity.person(person_id),
  account_type      wallet.account_type_t NOT NULL,
  currency          CHAR(3) NOT NULL,
  balance           DECIMAL(18,4) NOT NULL DEFAULT 0,
  available_balance DECIMAL(18,4) NOT NULL DEFAULT 0,
  status            wallet.account_status_t NOT NULL DEFAULT 'active',
  opened_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at         TIMESTAMPTZ,
  UNIQUE (person_id, account_type, currency)
);
CREATE INDEX IF NOT EXISTS idx_account_person ON wallet.account (person_id);

CREATE TABLE IF NOT EXISTS wallet.ledger_entry (
  entry_id        UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  transaction_id  UUID NOT NULL,                       -- groups debit/credit pair
  account_id      UUID NOT NULL REFERENCES wallet.account(account_id),
  direction       wallet.ledger_dir_t NOT NULL,
  amount          DECIMAL(18,4) NOT NULL CHECK (amount > 0),
  currency        CHAR(3) NOT NULL,
  entry_type      wallet.entry_type_t NOT NULL,
  reference_type  TEXT,
  reference_id    UUID,
  operator_id     UUID,
  posted_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  effective_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Append-only enforcement: revoke UPDATE/DELETE in production via:
--   REVOKE UPDATE, DELETE ON wallet.ledger_entry FROM PUBLIC;
CREATE INDEX IF NOT EXISTS idx_ledger_account_posted ON wallet.ledger_entry (account_id, posted_at DESC);
CREATE INDEX IF NOT EXISTS idx_ledger_txn            ON wallet.ledger_entry (transaction_id);

CREATE TABLE IF NOT EXISTS wallet.hold (
  hold_id     UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  account_id  UUID NOT NULL REFERENCES wallet.account(account_id),
  amount      DECIMAL(18,4) NOT NULL CHECK (amount > 0),
  reason      wallet.hold_reason_t NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at  TIMESTAMPTZ NOT NULL,
  released_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_hold_account ON wallet.hold (account_id) WHERE released_at IS NULL;

-- ═════════════════════════════════════════════════════════════════════════
-- D3 · CREDIT ENGINE
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE credit.facility_status_t AS ENUM ('pending','active','suspended','frozen','closed');
  CREATE TYPE credit.change_type_t     AS ENUM ('increase','decrease','freeze','unfreeze','revoke','reinstate');
  CREATE TYPE credit.trigger_source_t  AS ENUM ('rules_engine','manual_underwriter','customer_request','regulator_order','self_exclusion');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS credit.facility (
  facility_id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id            UUID NOT NULL REFERENCES identity.person(person_id),
  status               credit.facility_status_t NOT NULL DEFAULT 'pending',
  currency             CHAR(3) NOT NULL,
  origination_limit    DECIMAL(18,4) NOT NULL,
  current_limit        DECIMAL(18,4) NOT NULL,
  available_credit     DECIMAL(18,4) NOT NULL,
  outstanding_balance  DECIMAL(18,4) NOT NULL DEFAULT 0,
  utilisation_pct      DECIMAL(5,2)  NOT NULL DEFAULT 0,
  apr                  DECIMAL(5,2)  NOT NULL DEFAULT 0,
  repayment_terms_days INT NOT NULL DEFAULT 30,
  affordability_score  INT NOT NULL DEFAULT 50 CHECK (affordability_score BETWEEN 0 AND 100),
  originated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_reviewed_at     TIMESTAMPTZ,
  next_review_due      TIMESTAMPTZ,
  UNIQUE (person_id, currency)
);
CREATE INDEX IF NOT EXISTS idx_facility_person ON credit.facility (person_id);
CREATE INDEX IF NOT EXISTS idx_facility_status ON credit.facility (status);

CREATE TABLE IF NOT EXISTS credit.limit_event (
  event_id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  facility_id       UUID NOT NULL REFERENCES credit.facility(facility_id),
  previous_limit    DECIMAL(18,4) NOT NULL,
  new_limit         DECIMAL(18,4) NOT NULL,
  delta             DECIMAL(18,4) NOT NULL,
  change_type       credit.change_type_t NOT NULL,
  trigger_source    credit.trigger_source_t NOT NULL,
  rule_id           TEXT,                              -- FalkorDB :Rule.id (e.g. 'R023')
  rule_version      INT,
  actor_id          TEXT,
  reason_code       TEXT NOT NULL,                    -- :ReasonCode.code (e.g. 'LOSS_CHASE')
  reason_narrative  TEXT,
  contributing_rules JSONB DEFAULT '[]'::jsonb,
  feature_snapshot  JSONB,                            -- the values at decision time (audit gold)
  effective_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_limit_event_facility ON credit.limit_event (facility_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_limit_event_rule     ON credit.limit_event (rule_id);

CREATE TABLE IF NOT EXISTS credit.drawdown (
  drawdown_id  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  facility_id  UUID NOT NULL REFERENCES credit.facility(facility_id),
  amount       DECIMAL(18,4) NOT NULL CHECK (amount > 0),
  operator_id  UUID,
  bet_id       UUID,
  drawn_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  repaid_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_drawdown_facility ON credit.drawdown (facility_id, drawn_at DESC);

-- Shadow-mode log: rules in status=shadow record would-have-fired here
-- WITHOUT mutating credit.facility. CI checks drift between shadow and active.
CREATE TABLE IF NOT EXISTS credit.rule_shadow_log (
  shadow_id        UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  facility_id      UUID NOT NULL REFERENCES credit.facility(facility_id),
  rule_id          TEXT NOT NULL,
  rule_version     INT NOT NULL,
  would_have_effect credit.change_type_t,
  would_have_args  JSONB,
  feature_snapshot JSONB,
  evaluated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_shadow_rule ON credit.rule_shadow_log (rule_id, evaluated_at DESC);

-- credit.rule — declarative rule definitions (spec §3.3).
-- Mirror of FalkorDB :Rule nodes. Init seeds this table from the YAML+graph
-- so SQL-driven hot-deploy mutation per spec §4.2 is possible without
-- re-seeding the graph. Authoritative copy is still the YAML in
-- ontology/rules/{core,states,federal}/; this table is a queryable replica.
DO $$ BEGIN
  CREATE TYPE credit.rule_status_t AS ENUM ('shadow','active','retired');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS credit.rule (
  rule_id              TEXT PRIMARY KEY,
  rule_name            TEXT NOT NULL,
  rule_type            TEXT NOT NULL,                 -- effect: block_drawdown | freeze | decrease | increase | ...
  tier                 INT NOT NULL,
  priority             INT NOT NULL,
  condition_json       JSONB NOT NULL,                -- {"dsl": "...", "version": 1}
  action_json          JSONB NOT NULL,                -- effect_args
  jurisdiction_scope   TEXT[] NOT NULL DEFAULT '{}',
  operator_scope       TEXT[] NOT NULL DEFAULT '{}',
  segment_scope        TEXT[] NOT NULL DEFAULT '{}',
  status               credit.rule_status_t NOT NULL DEFAULT 'shadow',
  shadow_until         TIMESTAMPTZ,
  threshold_provenance TEXT,
  description          TEXT,
  source_file          TEXT,
  active               BOOLEAN GENERATED ALWAYS AS (status = 'active') STORED,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_by           TEXT NOT NULL DEFAULT 'seed_ontology'
);
CREATE INDEX IF NOT EXISTS idx_rule_status   ON credit.rule (status);
CREATE INDEX IF NOT EXISTS idx_rule_priority ON credit.rule (priority DESC);
CREATE INDEX IF NOT EXISTS idx_rule_juris    ON credit.rule USING GIN (jurisdiction_scope);

-- ═════════════════════════════════════════════════════════════════════════
-- D4 · PLATFORM BINDINGS
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE platform.operator_type_t  AS ENUM ('sportsbook','casino','exchange','lottery','fantasy','poker');
  CREATE TYPE platform.operator_status_t AS ENUM ('onboarding','live','suspended','offboarded');
  CREATE TYPE platform.binding_status_t  AS ENUM ('active','suspended','revoked');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS platform.operator (
  operator_id      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  operator_name    TEXT NOT NULL,
  operator_type    platform.operator_type_t NOT NULL,
  jurisdiction_code TEXT NOT NULL,
  api_endpoint     TEXT,
  webhook_secret_id UUID,
  status           platform.operator_status_t NOT NULL DEFAULT 'onboarding',
  onboarded_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS platform.binding (
  binding_id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id           UUID NOT NULL REFERENCES identity.person(person_id),
  operator_id         UUID NOT NULL REFERENCES platform.operator(operator_id),
  operator_player_id  TEXT NOT NULL,
  binding_token_hash  TEXT NOT NULL,                  -- store hash, not the JWT itself
  scopes              TEXT[] NOT NULL DEFAULT '{}',
  status              platform.binding_status_t NOT NULL DEFAULT 'active',
  per_operator_limit  DECIMAL(18,4),
  bound_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_used_at        TIMESTAMPTZ,
  revoked_at          TIMESTAMPTZ,
  revocation_reason   TEXT,
  UNIQUE (operator_id, operator_player_id)
);
CREATE INDEX IF NOT EXISTS idx_binding_person   ON platform.binding (person_id);
CREATE INDEX IF NOT EXISTS idx_binding_operator ON platform.binding (operator_id);
CREATE INDEX IF NOT EXISTS idx_binding_active   ON platform.binding (status) WHERE status = 'active';

-- ═════════════════════════════════════════════════════════════════════════
-- D5 · TRANSACTIONS & ACTIVITY
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE activity.product_type_t   AS ENUM ('sports','casino','live','lottery','poker');
  CREATE TYPE activity.funding_source_t AS ENUM ('cash','credit','bonus','mixed');
  CREATE TYPE activity.bet_status_t     AS ENUM ('pending','won','lost','void','cashout');
  CREATE TYPE activity.txn_status_t     AS ENUM ('requested','approved','declined','completed','reversed');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS activity.bet (
  bet_id           UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id        UUID NOT NULL REFERENCES identity.person(person_id),
  operator_id      UUID NOT NULL REFERENCES platform.operator(operator_id),
  binding_id       UUID NOT NULL REFERENCES platform.binding(binding_id),
  product_type     activity.product_type_t NOT NULL,
  market           TEXT,
  stake            DECIMAL(18,4) NOT NULL,
  potential_payout DECIMAL(18,4),
  odds             DECIMAL(10,4),
  funding_source   activity.funding_source_t NOT NULL,
  credit_drawn     DECIMAL(18,4) NOT NULL DEFAULT 0,
  status           activity.bet_status_t NOT NULL DEFAULT 'pending',
  placed_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  settled_at       TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_bet_person_placed ON activity.bet (person_id, placed_at DESC);

CREATE TABLE IF NOT EXISTS activity.deposit (
  deposit_id           UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id            UUID NOT NULL REFERENCES identity.person(person_id),
  operator_id          UUID REFERENCES platform.operator(operator_id),
  payment_method       TEXT NOT NULL,
  amount               DECIMAL(18,4) NOT NULL CHECK (amount > 0),
  currency             CHAR(3) NOT NULL,
  status               activity.txn_status_t NOT NULL DEFAULT 'requested',
  source_account_hash  TEXT,
  requested_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_deposit_person_requested ON activity.deposit (person_id, requested_at DESC);

CREATE TABLE IF NOT EXISTS activity.withdrawal (
  withdrawal_id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id                UUID NOT NULL REFERENCES identity.person(person_id),
  operator_id              UUID REFERENCES platform.operator(operator_id),
  payment_method           TEXT NOT NULL,
  amount                   DECIMAL(18,4) NOT NULL CHECK (amount > 0),
  currency                 CHAR(3) NOT NULL,
  status                   activity.txn_status_t NOT NULL DEFAULT 'requested',
  source_account_hash      TEXT,
  destination_account_hash TEXT,
  aml_review_id            UUID,
  requested_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at             TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_withdrawal_person_requested ON activity.withdrawal (person_id, requested_at DESC);

CREATE TABLE IF NOT EXISTS activity.session (
  session_id       UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id        UUID NOT NULL REFERENCES identity.person(person_id),
  operator_id      UUID REFERENCES platform.operator(operator_id),
  device_id        UUID REFERENCES identity.device(device_id),
  started_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  ended_at         TIMESTAMPTZ,
  duration_seconds INT,
  bets_placed      INT NOT NULL DEFAULT 0,
  net_position     DECIMAL(18,4) NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_session_person_started ON activity.session (person_id, started_at DESC);

-- ═════════════════════════════════════════════════════════════════════════
-- D6 · RESPONSIBLE PLAY
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE rg.limit_scope_t      AS ENUM ('global','per_operator','per_product');
  CREATE TYPE rg.limit_type_t       AS ENUM (
    'deposit_daily','deposit_weekly','deposit_monthly',
    'loss_daily','loss_weekly','loss_monthly',
    'session_duration','wager_daily');
  CREATE TYPE rg.set_by_t           AS ENUM ('player','operator','regulator','system');
  CREATE TYPE rg.exclusion_scope_t  AS ENUM ('single_operator','platform_wide','gamstop_equivalent');
  CREATE TYPE rg.reason_category_t  AS ENUM ('voluntary','regulator_imposed','provider_initiated');
  CREATE TYPE rg.assessment_type_t  AS ENUM ('open_banking','declared_income','document_verified','enhanced');
  CREATE TYPE rg.income_band_t      AS ENUM ('lt_500','500_1000','1000_2500','2500_5000','gt_5000');
  CREATE TYPE rg.signal_type_t      AS ENUM (
    'loss_chasing','velocity_spike','night_play_increase',
    'declined_card_retry','limit_breach_attempts','session_length_anomaly');
  CREATE TYPE rg.severity_t         AS ENUM ('info','low','medium','high','critical');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS rg.player_limits (
  limit_id        UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id       UUID NOT NULL REFERENCES identity.person(person_id),
  scope           rg.limit_scope_t NOT NULL,
  operator_id     UUID REFERENCES platform.operator(operator_id),
  limit_type      rg.limit_type_t NOT NULL,
  limit_value     DECIMAL(18,4) NOT NULL,
  currency        CHAR(3),
  set_by          rg.set_by_t NOT NULL,
  effective_from  TIMESTAMPTZ NOT NULL DEFAULT now(),
  effective_to    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_player_limit_person ON rg.player_limits (person_id);

CREATE TABLE IF NOT EXISTS rg.self_exclusion (
  exclusion_id     UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id        UUID NOT NULL REFERENCES identity.person(person_id),
  scope            rg.exclusion_scope_t NOT NULL,
  operator_id      UUID REFERENCES platform.operator(operator_id),
  duration         TEXT NOT NULL,
  started_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  ends_at          TIMESTAMPTZ,
  reason_category  rg.reason_category_t NOT NULL DEFAULT 'voluntary'
);
CREATE INDEX IF NOT EXISTS idx_self_exclusion_person ON rg.self_exclusion (person_id);

CREATE TABLE IF NOT EXISTS rg.affordability_assessment (
  assessment_id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id              UUID NOT NULL REFERENCES identity.person(person_id),
  assessment_type        rg.assessment_type_t NOT NULL,
  disposable_income_band rg.income_band_t,
  data_source            TEXT,
  valid_until            TIMESTAMPTZ NOT NULL,
  created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_aff_person ON rg.affordability_assessment (person_id, created_at DESC);

CREATE TABLE IF NOT EXISTS rg.harm_signal (
  signal_id     UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id     UUID NOT NULL REFERENCES identity.person(person_id),
  signal_type   rg.signal_type_t NOT NULL,
  severity      rg.severity_t NOT NULL,
  score         DECIMAL(3,2) CHECK (score BETWEEN 0 AND 1),
  window_start  TIMESTAMPTZ NOT NULL,
  window_end    TIMESTAMPTZ NOT NULL,
  features_json JSONB,
  actioned      BOOLEAN NOT NULL DEFAULT FALSE,
  action_taken  TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_harm_person_created ON rg.harm_signal (person_id, created_at DESC);

-- ═════════════════════════════════════════════════════════════════════════
-- D7 · COMPLIANCE & AUDIT
-- ═════════════════════════════════════════════════════════════════════════

DO $$ BEGIN
  CREATE TYPE audit.actor_type_t       AS ENUM ('customer','operator','underwriter','system','regulator');
  CREATE TYPE compliance.case_type_t   AS ENUM ('AML','SAR','STR','fraud','welfare','other');
  CREATE TYPE compliance.case_status_t AS ENUM ('open','investigating','escalated','closed');
  CREATE TYPE compliance.dsr_type_t    AS ENUM ('access','rectification','erasure','portability','restriction');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- Hash-chained audit log. See src/vm/audit/hash_chain.py for the writer.
-- DO NOT INSERT directly — use audit.append_event() function (see hash_chain.sql).
CREATE TABLE IF NOT EXISTS audit.event_log (
  log_id        UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  sequence_no   BIGSERIAL NOT NULL UNIQUE,            -- monotonic, no gaps
  actor_type    audit.actor_type_t NOT NULL,
  actor_id      TEXT NOT NULL,
  action        TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  resource_id   UUID,
  payload       JSONB,
  payload_hash  TEXT NOT NULL,                        -- sha256(payload::text)
  previous_hash TEXT NOT NULL,                        -- chains to prior row's row_hash
  row_hash      TEXT NOT NULL,                        -- sha256(sequence_no || payload_hash || previous_hash)
  occurred_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_audit_resource ON audit.event_log (resource_type, resource_id);
CREATE INDEX IF NOT EXISTS idx_audit_action   ON audit.event_log (action);
CREATE INDEX IF NOT EXISTS idx_audit_occurred ON audit.event_log (occurred_at);

-- Spec §6.5: daily merkle-root anchor.
-- One row per UTC day, sealing every event_log row whose occurred_at falls
-- in that day. The root is computed by vm.audit.merkle.compute_anchor and
-- written by record_anchor. external_witness is the publication target
-- (e.g. notarised hash on an external timestamping service); null until
-- the day is published. Tampering with any sealed row fails verify_anchor.
-- ═════════════════════════════════════════════════════════════════════════
-- D7b · §6.6 HSM-shaped VAULT (data minimisation)
-- ═════════════════════════════════════════════════════════════════════════
-- Raw PII (national IDs, document numbers, payment instruments) lives here
-- encrypted, never in the operational tables. Operational tables hold a
-- lookup hash from vault.hash_for_lookup(), letting us join without ever
-- needing to decrypt. In dev the AEAD key comes from VM_VAULT_KEY_HEX; in
-- prod the same interface is satisfied by KMS/HSM (see vm.compliance.vault).

CREATE TABLE IF NOT EXISTS vault.encrypted_blob (
  vault_id     UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  subject_id   UUID NOT NULL,                -- the person/entity the secret belongs to
  field_name   TEXT NOT NULL,                -- e.g. 'national_id', 'card_pan'
  ciphertext   BYTEA NOT NULL,               -- AES-GCM(nonce || ct || tag) in dev backend
  key_version  INT  NOT NULL,                -- supports rotation without rewrites
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (subject_id, field_name)
);
CREATE INDEX IF NOT EXISTS idx_vault_blob_subject ON vault.encrypted_blob (subject_id);

CREATE TABLE IF NOT EXISTS vault.key_registry (
  key_version  INT PRIMARY KEY,
  algorithm    TEXT NOT NULL DEFAULT 'AES-256-GCM',
  fingerprint  TEXT NOT NULL,                -- sha256 of the key (NOT the key itself)
  status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','retired')),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  retired_at   TIMESTAMPTZ
);

-- Spec §6.1: lawful-basis catalog. Source-of-truth lives in
-- ontology/compliance/processing_basis.yaml; bootstrap mirrors here.
DO $$ BEGIN
  CREATE TYPE compliance.lawful_basis_t AS ENUM (
    'consent', 'contract', 'legal_obligation', 'vital_interests',
    'public_task', 'legitimate_interests'
  );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS compliance.processing_basis (
  table_name        TEXT NOT NULL,
  purpose           TEXT NOT NULL,
  lawful_basis      compliance.lawful_basis_t NOT NULL,
  retention_days    INT NOT NULL,
  dpia_required     BOOLEAN NOT NULL DEFAULT FALSE,
  citation          TEXT,
  notes             TEXT,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (table_name, purpose)
);
CREATE INDEX IF NOT EXISTS idx_pbasis_table ON compliance.processing_basis (table_name);

-- ═════════════════════════════════════════════════════════════════════════
-- Spec §6.2 · vm_app runtime role (NOSUPERUSER, NOBYPASSRLS)
-- ═════════════════════════════════════════════════════════════════════════
-- The default `vm` role is a superuser (Postgres docker default) and so
-- bypasses RLS regardless of FORCE. Production runtime MUST connect as
-- vm_app — same DB, no SUPERUSER, RLS bites. Schema migration + seeding
-- continue to use the privileged `vm` role.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'vm_app') THEN
    CREATE ROLE vm_app LOGIN PASSWORD 'vm_app' NOSUPERUSER NOBYPASSRLS;
  END IF;
END $$;
GRANT USAGE ON SCHEMA identity, wallet, credit, platform, activity, rg,
                       audit, compliance, ref, vault TO vm_app;
GRANT SELECT, INSERT, UPDATE, DELETE
  ON ALL TABLES IN SCHEMA identity, wallet, credit, platform, activity, rg,
                          audit, compliance, ref, vault TO vm_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA identity, wallet, credit, platform,
                                       activity, rg, audit, compliance,
                                       ref, vault TO vm_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA identity, wallet, credit, platform,
                                   activity, rg, audit, compliance, ref, vault
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO vm_app;

-- ═════════════════════════════════════════════════════════════════════════
-- Spec §6.2 · PURPOSE-BINDING ROW LEVEL SECURITY
-- ═════════════════════════════════════════════════════════════════════════
-- Reads of identity.person require the connection to set `vm.purpose` to a
-- string registered in compliance.processing_basis for this table. If
-- unset (or set to a purpose without a basis row), the policy returns zero
-- rows. FORCE makes the policy apply to the table owner too — without
-- FORCE, the application's `vm` user (which owns the schema) would bypass.
ALTER TABLE identity.person ENABLE ROW LEVEL SECURITY;
ALTER TABLE identity.person FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS identity_person_purpose_bound ON identity.person;
CREATE POLICY identity_person_purpose_bound ON identity.person
  FOR ALL
  USING (
    EXISTS (
      SELECT 1 FROM compliance.processing_basis
      WHERE table_name = 'identity.person'
        AND purpose = current_setting('vm.purpose', true)
    )
  )
  WITH CHECK (
    EXISTS (
      SELECT 1 FROM compliance.processing_basis
      WHERE table_name = 'identity.person'
        AND purpose = current_setting('vm.purpose', true)
    )
  );

CREATE TABLE IF NOT EXISTS audit.daily_anchor (
  anchor_date         DATE PRIMARY KEY,
  event_count         BIGINT NOT NULL,
  first_sequence_no   BIGINT,
  last_sequence_no    BIGINT,
  merkle_root         TEXT NOT NULL,
  external_witness    TEXT,
  external_witness_at TIMESTAMPTZ,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS compliance.case (
  case_id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id                UUID NOT NULL REFERENCES identity.person(person_id),
  case_type                compliance.case_type_t NOT NULL,
  severity                 rg.severity_t NOT NULL DEFAULT 'medium',
  opened_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
  opened_by                TEXT NOT NULL,
  status                   compliance.case_status_t NOT NULL DEFAULT 'open',
  narrative                TEXT,
  supporting_evidence_refs JSONB DEFAULT '[]'::jsonb,
  closed_at                TIMESTAMPTZ,
  regulator_filed_at       TIMESTAMPTZ,
  regulator_reference      TEXT
);

CREATE TABLE IF NOT EXISTS compliance.dsr (
  dsr_id                UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  person_id             UUID NOT NULL REFERENCES identity.person(person_id),
  request_type          compliance.dsr_type_t NOT NULL,
  submitted_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  sla_due_at            TIMESTAMPTZ NOT NULL,
  fulfilled_at          TIMESTAMPTZ,
  response_artefact_ref TEXT
);

-- ═════════════════════════════════════════════════════════════════════════
-- D8 · REFERENCE & CONFIG (slowly-changing dimension)
-- ═════════════════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS ref.jurisdictions (
  code            TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  regulator       TEXT NOT NULL,
  banned          BOOLEAN NOT NULL DEFAULT FALSE,
  effective_from  TIMESTAMPTZ NOT NULL DEFAULT now(),
  effective_to    TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS ref.currencies (
  code   CHAR(3) PRIMARY KEY,
  name   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ref.products (
  product_id      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  product_type    activity.product_type_t NOT NULL,
  name            TEXT NOT NULL,
  effective_from  TIMESTAMPTZ NOT NULL DEFAULT now(),
  effective_to    TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS ref.feature_flags (
  flag_key      TEXT PRIMARY KEY,
  flag_value    JSONB NOT NULL,
  description   TEXT,
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- T_REF_OPERATOR_CONTRACTS (spec §3.8) — slowly-changing dimension of
-- per-operator contractual terms. One row per (operator, term_type,
-- validity window); at most one active row per (operator, term_type).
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

-- ═════════════════════════════════════════════════════════════════════════
-- vm_meta · Schema versioning
-- ═════════════════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS vm_meta.schema_version (
  version       INT PRIMARY KEY,
  applied_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  description   TEXT
);
INSERT INTO vm_meta.schema_version (version, description)
VALUES (1, 'Initial schema — all 8 spec domains + audit hash chain shell')
ON CONFLICT (version) DO NOTHING;

-- ═════════════════════════════════════════════════════════════════════════
-- LISTEN/NOTIFY trigger for the feature projector (D5 → DragonflyDB)
-- ═════════════════════════════════════════════════════════════════════════

CREATE OR REPLACE FUNCTION vm_meta.notify_event()
RETURNS TRIGGER AS $$
BEGIN
  PERFORM pg_notify(
    'vm_events',
    json_build_object(
      'channel',  TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME,
      'op',       TG_OP,
      'person_id', NEW.person_id,
      'row_id',    NEW.deposit_id::text  -- adapter-specific in real triggers
    )::text
  );
  RETURN NEW;
END $$ LANGUAGE plpgsql;

-- Triggers attached per-table by feature_projector setup; not auto-attached here.
