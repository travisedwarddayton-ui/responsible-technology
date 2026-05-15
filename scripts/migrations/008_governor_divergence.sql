-- 008_governor_divergence.sql
-- Person-scoped (lives in each vm_person_<uuid>) — see manifest.yaml.
--
-- ADR-018 strangler migration support: during C16-C18 the regulatory
-- governor runs as a shadow alongside the production primary
-- (currently the Phase-B LIVE LangGraph in i2c.py). Every Phase-B
-- request that produces a disagreement between the governor and the
-- production primary lands one row here.
--
-- Distinct from audit.live_divergence (migration 006):
--   · audit.live_divergence       LIVE-LangGraph vs legacy Evaluator
--                                  (the C11/C12 shadow ledger)
--   · audit.governor_divergence   regulatory-governor vs whichever
--                                  primary is currently authoritative
--                                  (langgraph OR legacy via VM_HOT_PATH)
--
-- Both exist concurrently during the strangler arc. Once C18 has flipped
-- and the legacy Evaluator + Phase-B LIVE graph are retired, the
-- live_divergence ledger becomes historical; governor_divergence
-- becomes the load-bearing observability surface for the governor
-- vs whatever its NEXT differential target is (e.g. a future compiled
-- bytecode predicate engine).
--
-- INSERT-only from the runtime. Schema mirrors audit.live_divergence
-- so SQL queries can union both ledgers when an operator wants the
-- complete picture across the strangler window.

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.governor_divergence (
  divergence_id           UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
  recorded_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),

  -- Context — what request triggered the side-by-side run.
  auth_request_id         TEXT,
  binding_id              UUID,
  jurisdiction            TEXT,

  -- Which production path was primary. During the strangler this is
  -- 'langgraph' or 'legacy' (matches VM_HOT_PATH); after C18 flips
  -- it becomes 'governor' and this column documents the previous
  -- engine in case of regressions.
  primary_path            TEXT         NOT NULL
                          CHECK (primary_path IN ('legacy', 'langgraph', 'governor')),

  -- Production-primary result (whatever responded to i2c).
  primary_decision        TEXT         NOT NULL,
  primary_reason_code     TEXT,
  primary_winning_rule_id TEXT,

  -- Governor result (always dry-run during the strangler).
  governor_decision       TEXT         NOT NULL,
  governor_reason_code    TEXT,
  governor_winning_rule_id TEXT,
  governor_artifact_id    TEXT,

  -- Discriminator — the first axis on which they disagreed.
  diff_kind               TEXT         NOT NULL
                          CHECK (diff_kind IN ('decision', 'reason_code',
                                               'winning_rule', 'firing_set')),

  -- Full payloads for forensics.
  primary_firings         JSONB        NOT NULL DEFAULT '[]',
  governor_firings        JSONB        NOT NULL DEFAULT '[]',
  feature_snapshot        JSONB        NOT NULL DEFAULT '{}',

  -- Observability — how long the governor took (the shadow run is
  -- off the critical path, but tracking latency catches a slow
  -- governor before C18 promotes it to primary).
  governor_latency_ms     INTEGER      NOT NULL DEFAULT 0
);

COMMENT ON TABLE audit.governor_divergence IS
  'ADR-018 strangler — disagreements between the regulatory governor '
  '(running as shadow) and the current production primary on Phase-B '
  'requests. Steady-state count is the gate that has to be zero before '
  'C18 promotes the governor to primary.';

CREATE INDEX IF NOT EXISTS idx_gov_divergence_recorded
  ON audit.governor_divergence (recorded_at DESC);

CREATE INDEX IF NOT EXISTS idx_gov_divergence_kind
  ON audit.governor_divergence (diff_kind, recorded_at DESC);

CREATE INDEX IF NOT EXISTS idx_gov_divergence_path
  ON audit.governor_divergence (primary_path, recorded_at DESC);

GRANT USAGE ON SCHEMA audit TO vm_app;
GRANT SELECT, INSERT ON audit.governor_divergence TO vm_app;
