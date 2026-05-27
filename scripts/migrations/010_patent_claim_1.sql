-- Migration 010 — patent claim 1(b) parameters + claim 1(d-g) cash balance.
--
-- Claim 1(b) requires the credit threshold be calculated from age, credit
-- score, monthly salary, monthly rent/mortgage, monthly food expense,
-- monthly health/medical expense. Age is derived from date_of_birth +
-- credit_score is screening_pgsi_score (already in schema). The four
-- financial parameters are new:

ALTER TABLE identity.person
  ADD COLUMN IF NOT EXISTS annual_salary             DECIMAL(18,2),
  ADD COLUMN IF NOT EXISTS monthly_rent_or_mortgage  DECIMAL(18,2),
  ADD COLUMN IF NOT EXISTS monthly_food_expense      DECIMAL(18,2),
  ADD COLUMN IF NOT EXISTS monthly_health_expense    DECIMAL(18,2);

COMMENT ON COLUMN identity.person.annual_salary IS
  'Patent §1(b) — user-attested annual gross salary in their currency. '
  'Used by phase_underwriting to compute the initial credit threshold X.';

COMMENT ON COLUMN identity.person.monthly_rent_or_mortgage IS
  'Patent §1(b) — monthly housing cost.';

COMMENT ON COLUMN identity.person.monthly_food_expense IS
  'Patent §1(b) — monthly food expense.';

COMMENT ON COLUMN identity.person.monthly_health_expense IS
  'Patent §1(b) — monthly health insurance + medical expenses combined.';

-- Claim 1(d-g) requires a `cash balance C` distinct from the credit line.
-- Today credit.facility tracks current_limit (= X) and outstanding_balance
-- but no separate cash balance. C is the user's deposited cash inside the
-- wagering system that the two-tier auth path uses BEFORE drawing on X.

ALTER TABLE credit.facility
  ADD COLUMN IF NOT EXISTS cash_balance DECIMAL(18,4) NOT NULL DEFAULT 0;

COMMENT ON COLUMN credit.facility.cash_balance IS
  'Patent §1(d-g) — user''s deposited cash inside the wagering system. '
  'Two-tier auth: cost S first compared to C; if S>C, then S-C compared to X.';
