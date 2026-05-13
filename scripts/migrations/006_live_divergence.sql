-- 006_live_divergence.sql
-- Person-scoped (lives in each vm_person_<uuid>) — see manifest.yaml.
--
-- ADR-015 trust-contract clause 5: differential testing between the
-- LIVE LangGraph and the legacy Evaluator runs on every production
-- decision. Disagreements land here so the operator can read the
-- steady-state divergence rate before flipping the hot path (C12).
--
-- This table is per-person because:
--   1. The decisions it records are per-person — the LIVE graph
--      runs inside `scoped_dsn(vm_person_<uuid>)`, so the natural
--      write target is the same DB.
--   2. A regulator inspecting Person X should see Person X's
--      decision divergences without us having to cross-DB join.
--
-- The ledger is INSERT-only from the runtime; manual SELECTs by an
-- operator are the only reader path. `vm_app` does NOT have DELETE
-- (history is sticky once written — same posture as audit.event_log).

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.live_divergence (
  divergence_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  recorded_at          TIMESTAMPTZ NOT NULL DEFAULT now(),

  -- Context — what request triggered the side-by-side run.
  auth_request_id      TEXT,
  binding_id           UUID,
  jurisdiction         TEXT,

  -- Live-graph result.
  live_decision        TEXT NOT NULL,
  live_reason_code     TEXT,
  live_winning_rule_id TEXT,
  live_artifact_id     TEXT,

  -- Legacy-evaluator result.
  legacy_decision      TEXT NOT NULL,
  legacy_reason_code   TEXT,
  legacy_winning_rule_id TEXT,

  -- Discriminator — a stable column the operator filters on. NULL
  -- ⇒ agreement (so this row was never written), 'decision' /
  -- 'reason_code' / 'winning_rule' / 'firing_set' = the dimension
  -- that disagrees.
  diff_kind            TEXT NOT NULL
                       CHECK (diff_kind IN ('decision', 'reason_code',
                                            'winning_rule', 'firing_set')),

  -- Full payloads for forensics — the firings list each side computed
  -- so we can replay the disagreement at debug time.
  live_firings         JSONB NOT NULL DEFAULT '[]',
  legacy_firings       JSONB NOT NULL DEFAULT '[]',

  -- Feature snapshot captured by the LIVE side; same shape as
  -- credit.limit_event.feature_snapshot. Lets a regulator pin the
  -- divergence to a specific feature value at a specific instant.
  feature_snapshot     JSONB NOT NULL DEFAULT '{}'
);

COMMENT ON TABLE audit.live_divergence IS
  'ADR-015 clause 5 — differential check between LIVE LangGraph and '
  'legacy Evaluator. INSERT-only from the runtime. Steady-state '
  'count must be zero for a sustained window before C12 flip.';

CREATE INDEX IF NOT EXISTS idx_live_divergence_recorded
  ON audit.live_divergence (recorded_at DESC);

CREATE INDEX IF NOT EXISTS idx_live_divergence_kind
  ON audit.live_divergence (diff_kind, recorded_at DESC);

-- The runtime role writes; nobody DELETEs. Match the audit.event_log
-- privilege posture.
GRANT USAGE ON SCHEMA audit TO vm_app;
GRANT SELECT, INSERT ON audit.live_divergence TO vm_app;
