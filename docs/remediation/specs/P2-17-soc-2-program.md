---
spec_id: P2-17
gap_section: "SO-1: SOC 2 Type II program substrate"
priority: P2
item_type: infra_change
affected_files:
  - docs/decisions.md   # ADR with auditor + framework choice
affected_tests: []
blocked_by:
  - P2-14   # hosting must be set; auditor will require it
---

# P2-17 — SOC 2 Type II program (external attestation)

## Problem

Marketing claims SOC 2 Type II. Technical substrate is partially
present (audit chain, merkle anchors, RLS, processing-basis catalogue,
vault). Operational substrate is not visible in the codebase: access
reviews, change management records, vendor risk register,
incident-response runbooks, security awareness training, business
continuity plan. SOC 2 Type II is a 12-month observation window;
substrate must exist + run for that window before attestation.

## Routing

`item_type: infra_change` — external compliance program. Routes to
human_review. Cannot be done by code.

## Phased plan

### Phase 1 — Scope decision (1-2 months)

- Trust Service Criteria (TSC) to include:
  - **Security** (mandatory)
  - **Availability** (likely — operators care)
  - **Confidentiality** (likely — payment + PII)
  - **Privacy** (possibly — depends on jurisdiction overlap with GDPR)
  - **Processing Integrity** (possibly — credit decisions)
- Auditor selection (Big-4 vs specialist firm).
- Framework alignment: NIST 800-53? CIS Controls? ISO 27001 overlap?

### Phase 2 — Gap assessment (1-2 months)

Auditor walks through current state vs. selected TSC. Outputs a gap
report. Existing technical substrate (audit chain, RLS, vault,
LangGraph audit emission) covers a meaningful slice of Security +
Processing Integrity controls. Operational substrate gaps:
- Access reviews — quarterly review of IAM, DB roles, code repo
  permissions, deploy keys.
- Change management — every prod change has a ticket, an approver,
  a test record, a rollback plan.
- Incident response — runbooks for: data exposure, integrity break
  (audit chain break detected), operator-side breach, regulator
  inquiry.
- Vendor risk — register for i2c, Cross River Bank, AWS, Onfido/Jumio,
  TrueLayer/Plaid, etc. Each carries a risk score + annual review.
- BCDR — business continuity + disaster recovery plan; RTO/RPO
  declared per component.

### Phase 3 — Implementation (3-6 months)

Per-control evidence gathering. Most of this is process + tooling:
GRC platform (Vanta, Drata, Secureframe) to automate evidence
collection. Technical work is small:
- Quarterly access-review reports (cron + script + sign-off workflow).
- Change-management gate in CI (every merge to main has a ticket).
- Audit-log alerting on chain-break detection.

### Phase 4 — Type II observation window (6-12 months)

Controls run; evidence accrues. Auditor samples evidence at end of
window.

### Phase 5 — Attestation (1-2 months)

Auditor writes the report. Marketing claim becomes accurate.

## Acceptance criteria

For the human reviewer:

1. Attestation letter from a registered CPA firm with the chosen TSC scope.
2. Public-facing trust page references the report; full report
   available under NDA.
3. Each control has documented owner + evidence collection cadence.

## Invariants

- I1. Existing audit chain + merkle anchor mechanisms unchanged;
  they BECOME load-bearing for Processing Integrity attestation.
- I2. No new regulatory exposure created by the program (auditor will
  flag any).

## Tests

Out of scope.

## Rollback

Programs don't roll back — they wind down. If the attestation lapses,
marketing copy must change within 30 days.

## Risks

- **R1.** Cost: $50–150k for Type II first year. Recurring annual.
- **R2.** Auditor friction can stall engineering velocity. Build the
  GRC tooling early so evidence is automatic, not manual.
- **R3.** Claiming SOC 2 in marketing BEFORE attestation is the
  primary legal exposure. P0-3 marketing edit (downgrade or remove
  the claim) is the bridge until this program lands.
- **R4.** SOC 2 ≠ PCI ≠ HIPAA ≠ ISO 27001. Each has its own scope
  and audit. Map carefully which ones the business actually needs.
