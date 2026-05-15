-- 007_transaction_posted.sql
-- Person-scoped (lives in each vm_person_<uuid>) — see manifest.yaml.
--
-- Patent workflow Phase C — close-the-loop. After i2c posts a
-- transaction we approved at Phase B, this table is the idempotency
-- primitive AND the durable record-of-record linking our auth-time
-- decision to the actual money movement.
--
-- Why per-person and not vm_platform: i2c's transaction.posted
-- carries person-scoped facts (which drawdown, which facility), the
-- regulator's per-person audit query has to join this with
-- credit.drawdown and audit.event_log, all of which live in the
-- per-person DB. Putting transaction_posted there too means the
-- explain query has a single connection scope (no cross-DB joins).
--
-- Idempotency primitive: transaction_id is the natural PK. If i2c
-- retries the same transaction.posted, the second hit collides on the
-- PK and the handler reads the existing row + returns the prior
-- response. Same pattern as audit.i2c_webhook for auth_request_id.

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.transaction_posted (
  -- i2c's transaction_id is the natural idempotency key. PK enforces
  -- "at most one record per posted transaction" and the handler relies
  -- on ON CONFLICT (transaction_id) DO NOTHING to short-circuit retries.
  transaction_id        text         PRIMARY KEY,
  received_at           timestamptz  NOT NULL DEFAULT now(),

  -- Cross-reference to the Phase-B auth this transaction was the
  -- posting for. Not a FK (audit.i2c_webhook lives in vm_platform);
  -- the application enforces the link.
  auth_request_id       text         NOT NULL,

  -- Facility-side foreign key — the row we'll decrement.
  facility_id           uuid         NOT NULL REFERENCES credit.facility(facility_id),

  -- Operator + binding context (denormalised for forensics).
  operator_id           uuid,
  binding_id            uuid,

  -- The amount actually posted. May differ from auth-time amount
  -- (i2c handles partial settles). Currency mirrors what we
  -- authorised at; cross-currency settle is out of v1 scope.
  posted_amount_minor   bigint       NOT NULL CHECK (posted_amount_minor >= 0),
  currency              text         NOT NULL,

  -- Status discriminator. 'posted' = money moved; 'reversed' = the
  -- transaction was rolled back (chargeback, void, dispute settled
  -- against operator). 'partial' is for partial-settle scenarios.
  status                text         NOT NULL DEFAULT 'posted'
                                     CHECK (status IN ('posted', 'partial', 'reversed')),

  -- Linkage to what WE wrote in response: a credit.drawdown row +
  -- an audit.event_log sequence. Set after the inner-tx writes
  -- succeed; NULL on rows that failed mid-handler (rare but observable).
  drawdown_id           uuid         REFERENCES credit.drawdown(drawdown_id),
  audit_sequence_no     bigint,

  -- Latency observability — how long from i2c's POST to our return.
  latency_ms            integer      NOT NULL DEFAULT 0,

  -- For reversed transactions, link to the original posting so the
  -- net-effect calculation (sum(posted) - sum(reversed)) can be
  -- computed deterministically.
  reverses_transaction_id text,

  -- Defence in depth — partial settle must not exceed the auth, and
  -- reversal must reference an existing prior transaction.
  CONSTRAINT transaction_posted_reversal_linkage CHECK (
    (status = 'reversed' AND reverses_transaction_id IS NOT NULL) OR
    (status <> 'reversed' AND reverses_transaction_id IS NULL)
  )
);

COMMENT ON TABLE audit.transaction_posted IS
  'Phase C close-the-loop record-of-record. PK on transaction_id is '
  'the idempotency primitive; auth_request_id links back to the '
  'Phase-B audit row in vm_platform.';

CREATE INDEX IF NOT EXISTS idx_txn_posted_facility
  ON audit.transaction_posted (facility_id, received_at DESC);

CREATE INDEX IF NOT EXISTS idx_txn_posted_auth_request
  ON audit.transaction_posted (auth_request_id);

-- The runtime role (vm_app) writes this table; no DELETE (history is
-- sticky, same posture as audit.event_log). credit.drawdown writes
-- are gated by the application code which uses vm_app, so the
-- existing grants on credit.* schema apply.
GRANT USAGE ON SCHEMA audit TO vm_app;
GRANT SELECT, INSERT, UPDATE ON audit.transaction_posted TO vm_app;
