-- 001_decisions_replay.sql
-- Foundation for ADR-015 — Decision endpoints become LangGraphs compiled
-- from the FalkorDB :Rule subgraph, with trust/correctness as the
-- optimisation target (latency is a budget item).
--
-- This migration is the zero-behaviour-change foundation for that work:
--   1. Two nullable columns on credit.limit_event capture *which* compiled
--      rule artifact + rule_set version a decision was made against,
--      so future replays can load the original artifact rather than
--      whatever the current rule set happens to be.
--   2. audit.explain_divergence is the differential-test ledger: every
--      disagreement between the new LangGraph replay runtime and the
--      legacy vm.chat.tools.explain_decision Python implementation lands
--      here for human review. Steady-state row-count must be zero before
--      the legacy implementation can be retired.
--
-- Both changes are additive and non-breaking. Legacy rows in
-- credit.limit_event keep NULL for the new columns and replay in
-- "best-effort, version unknown" mode.

-- ── Versioned-artifact provenance on every decision ────────────────────
ALTER TABLE credit.limit_event
  ADD COLUMN IF NOT EXISTS rule_versions_hash   text,
  ADD COLUMN IF NOT EXISTS compiled_artifact_id text;

COMMENT ON COLUMN credit.limit_event.rule_versions_hash IS
  'sha256 over the (id, version) pairs of every rule that was loaded into '
  'the compiled LangGraph artifact this decision ran against. Used to '
  'detect rule-set drift at replay time. NULL on rows written before '
  'ADR-015 took effect.';

COMMENT ON COLUMN credit.limit_event.compiled_artifact_id IS
  'Opaque identifier of the cached compiled LangGraph artifact the '
  'decision was made against. Replay loads this exact artifact, not the '
  'current one. NULL on legacy rows.';


-- ── Differential-test ledger for the LangGraph migration ───────────────
CREATE TABLE IF NOT EXISTS audit.explain_divergence (
  divergence_id    uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  event_id         uuid NOT NULL REFERENCES credit.limit_event(event_id)
                       ON DELETE CASCADE,
  langgraph_notice text NOT NULL,
  legacy_notice    text NOT NULL,
  diff             jsonb NOT NULL,
  detected_at      timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE audit.explain_divergence IS
  'Differential-test ledger for the ADR-015 LangGraph migration. Every '
  'disagreement between the LangGraph explain runtime and the legacy '
  'Python implementation is recorded here for human review. The legacy '
  'implementation is retired only after this table has been empty for the '
  'agreed-upon shadow window. Empty in steady state.';

CREATE INDEX IF NOT EXISTS idx_explain_divergence_event
  ON audit.explain_divergence (event_id);

CREATE INDEX IF NOT EXISTS idx_explain_divergence_detected
  ON audit.explain_divergence (detected_at DESC);
