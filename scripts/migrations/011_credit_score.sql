-- Migration 011 — separate credit_score column distinct from PGSI.
-- Patent claim 1(b) says "credit score" + claim 2 says it comes from
-- a credit facility. PGSI is a gambling-harm signal, not a credit score.

ALTER TABLE identity.person
  ADD COLUMN IF NOT EXISTS credit_score INT
    CHECK (credit_score IS NULL OR (credit_score >= 300 AND credit_score <= 850));

COMMENT ON COLUMN identity.person.credit_score IS
  'Patent §1(b) credit score (FICO-shaped, 300-850). Per claim 2 sourced '
  'from a credit facility; demo posture accepts user-supplied at KYC.';
