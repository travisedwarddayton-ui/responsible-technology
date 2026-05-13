-- 005_i2c_webhook.sql
-- Platform-scoped (vm_platform) — see manifest.yaml.
--
-- The i2c decision webhook (POST /webhooks/i2c/decision) is the
-- sub-50ms hot path: i2c calls VM on every authorisation. Three
-- tables are needed in the shared platform DB to make that path
-- correct and auditable:
--
--   1. platform.i2c_card — maps i2c's card_token (their reference
--      to a cardholder credential) to OUR person_id. One row per
--      live card. The lookup happens once per webhook hit; it has
--      to be cheap and per-Person.
--
--   2. platform.i2c_webhook_secret — the shared HMAC secret with
--      i2c. Stored as a row (not env) so secret rotation is a
--      database transaction, not a deploy. `status='active'` is
--      the verifying key; older rows survive for a grace window
--      so in-flight signed requests still verify during rotation.
--
--   3. audit.i2c_webhook — append-only log of every webhook hit:
--      request_id (i2c's auth_request_id, UNIQUE — that's how we
--      deduplicate retries), signature_verified bool, decision +
--      reason_code we returned, latency_ms. The UNIQUE constraint
--      on request_id is the idempotency primitive — if i2c retries
--      the same request_id we read this row and return the prior
--      response without re-running the rules engine.
--
-- A new column on platform.operator (i2c_merchant_id) lets the
-- resolver map i2c's merchant_id field back to OUR operator_id.

CREATE SCHEMA IF NOT EXISTS platform;
CREATE SCHEMA IF NOT EXISTS audit;

-- Operator's i2c merchant identifier. i2c sends this in every
-- webhook; we need to map it back to OUR operator_id so the binding
-- check + audit ride-along run against the right rows.
DO $$ BEGIN
  ALTER TABLE platform.operator
    ADD COLUMN i2c_merchant_id text UNIQUE;
EXCEPTION WHEN duplicate_column THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS platform.i2c_card (
  card_token       text         PRIMARY KEY,
  person_id        uuid         NOT NULL,
  status           text         NOT NULL DEFAULT 'active'
                                CHECK (status IN ('active', 'revoked')),
  issued_at        timestamptz  NOT NULL DEFAULT now(),
  revoked_at       timestamptz,
  revocation_reason text,

  -- Either active with no revocation, or revoked with both stamps.
  CONSTRAINT i2c_card_state_consistent CHECK (
    (status = 'active'  AND revoked_at IS NULL) OR
    (status = 'revoked' AND revoked_at IS NOT NULL)
  )
);

COMMENT ON TABLE platform.i2c_card IS
  'ADR-017 + arch §2 — maps i2c card_token to our person_id. '
  'Read on every /webhooks/i2c/decision hit; routing key for the '
  'PersonRouter chase into the per-person database.';

CREATE INDEX IF NOT EXISTS idx_i2c_card_person
  ON platform.i2c_card (person_id);


CREATE TABLE IF NOT EXISTS platform.i2c_webhook_secret (
  secret_id     uuid         PRIMARY KEY DEFAULT gen_random_uuid(),
  -- HEX-encoded 32-byte HMAC key. Sized to fit SHA-256 cleanly.
  key_hex       text         NOT NULL CHECK (length(key_hex) = 64),
  status        text         NOT NULL DEFAULT 'active'
                             CHECK (status IN ('active', 'retired')),
  created_at    timestamptz  NOT NULL DEFAULT now(),
  retired_at    timestamptz,
  rotation_note text,

  -- Only ONE active secret at a time. The retired secrets exist so
  -- in-flight requests signed with the previous key continue to verify
  -- during a rotation window — we accept any secret whose status is
  -- still 'active' OR was 'retired' less than the grace window ago.
  -- Enforcing one-active via partial unique index:
  CONSTRAINT i2c_webhook_secret_state CHECK (
    (status = 'active'  AND retired_at IS NULL) OR
    (status = 'retired' AND retired_at IS NOT NULL)
  )
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_i2c_webhook_secret_one_active
  ON platform.i2c_webhook_secret (status)
  WHERE status = 'active';

COMMENT ON TABLE platform.i2c_webhook_secret IS
  'Shared HMAC secret with i2c for /webhooks/i2c/decision signature '
  'verification. Rotation is a row insert + status flip; never an env '
  'change + deploy.';


CREATE TABLE IF NOT EXISTS audit.i2c_webhook (
  -- i2c sends `auth_request_id` per auth attempt. We use it as a
  -- natural PK so retries collide and the second hit short-circuits
  -- via SELECT ... ON CONFLICT DO NOTHING RETURNING.
  auth_request_id      text         PRIMARY KEY,
  received_at          timestamptz  NOT NULL DEFAULT now(),

  -- Request metadata captured for audit. card_token / merchant_id /
  -- amount_minor / currency are denormalised here so an explain
  -- traversal can reconstruct the decision context without joining
  -- across vm_platform AND vm_person_<uuid>.
  card_token           text,
  i2c_merchant_id      text,
  amount_minor         bigint,
  currency             text,
  mcc                  text,

  -- Signature outcome.
  signature_verified   boolean      NOT NULL,
  signature_failure    text,        -- 'missing', 'malformed', 'mismatch', 'stale', NULL

  -- Resolution outcome — set if the request even got past sig verify.
  resolved_person_id   uuid,
  resolved_operator_id uuid,
  resolved_binding_id  uuid,
  resolution_failure   text,        -- 'card_unknown', 'merchant_unknown', 'no_binding', 'card_revoked', 'person_forgotten', NULL

  -- Decision outcome.
  decision             text         CHECK (decision IN (
                          'AUTHORISE', 'DECLINE', 'DECLINE_WITH_REASON'
                       ) OR decision IS NULL),
  reason_code          text,
  approved_amount_minor bigint,
  vm_decision_id       uuid,        -- credit.limit_event.event_id, in the per-person DB
  latency_ms           integer      NOT NULL DEFAULT 0
);

COMMENT ON TABLE audit.i2c_webhook IS
  'Append-only log of every /webhooks/i2c/decision attempt. The '
  'auth_request_id PK is also the idempotency key — a retry from i2c '
  'finds this row and returns the prior response unchanged.';

CREATE INDEX IF NOT EXISTS idx_i2c_webhook_received
  ON audit.i2c_webhook (received_at DESC);

CREATE INDEX IF NOT EXISTS idx_i2c_webhook_person
  ON audit.i2c_webhook (resolved_person_id, received_at DESC);


-- The runtime role (vm_app) needs SELECT/INSERT/UPDATE on all three.
-- The webhook router writes audit rows + reads card/secret; no DELETE.
GRANT USAGE ON SCHEMA platform, audit TO vm_app;
GRANT SELECT, INSERT, UPDATE ON platform.i2c_card           TO vm_app;
GRANT SELECT                      ON platform.i2c_webhook_secret TO vm_app;
GRANT SELECT, INSERT, UPDATE ON audit.i2c_webhook            TO vm_app;
