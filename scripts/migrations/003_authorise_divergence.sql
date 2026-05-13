-- 003_authorise_divergence.sql
-- Shadow-comparison ledger for the /authorise LangGraph migration (ADR-016).
--
-- Every /authorise call invokes BOTH the legacy `vm.evaluator.engine`
-- and the new LangGraph (ADR-016) when `VM_AUTHORISE_LANGGRAPH_ENABLED`
-- is on. The legacy result is canonical; the LangGraph result is
-- compared against it. Disagreements land here for human review. The
-- LangGraph cannot be promoted to canonical until this table has been
-- empty for the agreed shadow window.

CREATE TABLE IF NOT EXISTS audit.authorise_divergence (
  divergence_id           uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  request_id              uuid NOT NULL,
  binding_id              text,
  person_id               uuid,
  jurisdiction            text,
  legacy_decision         text NOT NULL,        -- 'AUTHORISE' | 'DECLINE' | 'AUTHORISE_WITH_REASON'
  legacy_rule_id          text,
  legacy_reason_code      text,
  langgraph_decision      text NOT NULL,
  langgraph_rule_id       text,
  langgraph_reason_code   text,
  legacy_firing_ids       jsonb NOT NULL DEFAULT '[]'::jsonb,
  langgraph_firing_ids    jsonb NOT NULL DEFAULT '[]'::jsonb,
  rule_versions_hash      text,
  compiled_artifact_id    text,
  diff                    jsonb NOT NULL,
  detected_at             timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE audit.authorise_divergence IS
  'Shadow-comparison ledger for the ADR-016 LangGraph /authorise migration. '
  'Each row is one disagreement between the legacy evaluator and the new '
  'LangGraph runtime. Empty in steady state. The LangGraph is not promoted '
  'to canonical until this table has been empty for the agreed shadow window.';

CREATE INDEX IF NOT EXISTS idx_authorise_divergence_detected
  ON audit.authorise_divergence (detected_at DESC);

CREATE INDEX IF NOT EXISTS idx_authorise_divergence_person
  ON audit.authorise_divergence (person_id, detected_at DESC);

CREATE INDEX IF NOT EXISTS idx_authorise_divergence_jurisdiction
  ON audit.authorise_divergence (jurisdiction, detected_at DESC);

-- GRANT for the runtime role — the /authorise handler runs as vm_app
-- and needs INSERT here. SELECT is granted too so observability code
-- can poll the table without superuser. UPDATE / DELETE are NOT granted
-- — divergence rows are append-only evidence of a trust-contract event.
GRANT SELECT, INSERT ON audit.authorise_divergence TO vm_app;
