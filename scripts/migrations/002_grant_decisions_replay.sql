-- 002_grant_decisions_replay.sql
-- Companion to 001 — the new objects need INSERT (and SELECT) granted to
-- the runtime role `vm_app`. We split this from 001 because:
--   * The migration immutability contract forbids editing 001 after it
--     has been applied (sha256 would drift).
--   * Production environments may not have a vm_app role yet (some
--     deployments grant via group). Keeping the GRANT separate lets
--     them skip this file with a documented justification.

-- ── audit.explain_divergence — written by the differential_check node ──
GRANT SELECT, INSERT ON audit.explain_divergence TO vm_app;

-- Specifically NOT granted: UPDATE, DELETE. Divergence rows are
-- evidence of a trust-contract event and must be append-only for the
-- runtime role, mirroring the immutability posture of audit.event_log.

-- ── credit.limit_event new columns — already INSERT-able via the row;
-- but the new columns need to be writable when the LIVE-mode commit
-- starts populating them. ALTER ... ADD COLUMN doesn't change row-level
-- grants, so this is a no-op today and a safety net for future grant
-- reorganisations. Listed explicitly for documentation, not effect.
COMMENT ON COLUMN credit.limit_event.rule_versions_hash IS
  'sha256 over the (id, version) pairs of every rule that was loaded into '
  'the compiled LangGraph artifact this decision ran against. Used to '
  'detect rule-set drift at replay time. NULL on rows written before '
  'ADR-015 took effect. Populated by the LIVE-mode commit node.';
