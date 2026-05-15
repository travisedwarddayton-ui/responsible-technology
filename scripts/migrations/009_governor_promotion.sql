-- 009_governor_promotion.sql
-- Platform-scoped (lives in vm_platform) — see manifest.yaml.
--
-- ADR-018 strangler step 2: the per-binding allowlist that flips the
-- production primary on Phase B from the LangGraph LIVE graph (C12) to
-- the regulatory governor (C15). An operator INSERTs a binding here
-- to promote it; DELETE reverts.
--
-- Why per-binding instead of a single global env flag:
--   · canary on a small subset of real production traffic before the
--     C18 flip-the-default
--   · revert one bad binding without restarting the service
--   · audit-trail of who promoted what, when (not just "the flag was on")
--
-- Why platform-scoped (vm_platform) instead of per-person:
--   the allowlist is cross-person — i2c routes by (card_token,
--   i2c_merchant_id) → binding_id which is a vm_platform concept.
--   Per-person tables can't carry the gate without a redundant lookup.
--
-- The hot-path reads this through a TTL-cached helper
-- (vm.governor.promotion.is_promoted) so the worst-case latency cost
-- of the allowlist check is one vm_platform SELECT every TTL_SECONDS
-- per worker.

CREATE SCHEMA IF NOT EXISTS platform;

CREATE TABLE IF NOT EXISTS platform.governor_promotion (
  binding_id       UUID         PRIMARY KEY,
  promoted_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
  promoted_by      TEXT         NOT NULL,
  note             TEXT
);

COMMENT ON TABLE platform.governor_promotion IS
  'ADR-018 strangler — per-binding allowlist promoting the regulatory '
  'governor to PRIMARY on Phase B for the listed bindings. Empty table '
  'means production behavior is identical to C16 (governor runs as '
  'shadow only). One row promotes one binding. Removing a row reverts '
  'instantly (cache TTL ≤ 5s per worker).';

CREATE INDEX IF NOT EXISTS idx_governor_promotion_promoted_at
  ON platform.governor_promotion (promoted_at DESC);

GRANT USAGE ON SCHEMA platform TO vm_app;
GRANT SELECT ON platform.governor_promotion TO vm_app;
-- Writes are operator-only via a separate role (or psql as vm
-- superuser). vm_app NEVER writes the allowlist; that would let a
-- compromised request handler self-promote.
