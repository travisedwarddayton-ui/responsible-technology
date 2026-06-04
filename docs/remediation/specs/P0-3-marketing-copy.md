---
spec_id: P0-3
gap_section: "OC-1 (ML-driven), OC-2 (SDKs), OC-3 (99.99% SLA)"
priority: P0
item_type: human_review
affected_files: []
affected_tests: []
blocked_by: []
---

# P0-3 — Marketing copy alignment (queued for human review)

## Problem

The WagerTrust commercial site (https://wagertrustgaming.com/) makes three claims that overshoot the as-built system:

1. **"ML-driven credit scoring"** — implementation is deterministic arithmetic in `phase_underwriting/nodes/underwrite.py:228`.
2. **"RESTful APIs and SDKs in 6 languages (JavaScript, Python, Ruby, PHP, Java, .NET)"** — zero SDKs exist in the repo.
3. **"99.99% uptime SLA"** — single-instance `docker-compose` topology cannot achieve this.

The website is **not** in this repo. The remediation graph routes this item to `human_review_node`; no autonomous edit is possible. The graph still benefits from a complete spec describing what the fix should look like, so the human reviewer (marketing/product) inherits the architect's analysis instead of being handed a flag.

## Routing

`item_type: human_review` — the graph emits this spec to `docs/human-review-queue.md` with the context below and marks the item `blocked` (does not block other P0 items from progressing).

## Recommended edits to the commercial site (for the human reviewer)

### Edit A — OC-1 "ML-driven" → "deterministic decision engine"

**Why the change strengthens the message:** "deterministic, fully auditable" is a *better* claim than "ML-driven" for a regulated credit product. A regulator reading "ML-driven" asks about model cards, training data, and bias audits. A regulator reading "deterministic, auditable, replayable" sees a system that already satisfies the explainability requirements they care about.

Suggested replacement wording:

> **Real-time, deterministic credit assessment.** Every decision is reproducible, replayable, and citation-grounded against statutory and regulator-recognised affordability inputs (age, income, fixed expenses, external credit signals). No black-box model — every reason code traces back to a specific rule and its source authority.

### Edit B — OC-2 SDK claim

Two options for the human reviewer:

- **Option 1 (fast):** Replace "SDKs in 6 languages" with "OpenAPI 3.1 specification — generate idiomatic clients in any language." This is honestly what the system provides today.
- **Option 2 (1-2 weeks of work):** Generate one or two SDKs from the OpenAPI spec (Python + JS are the highest-leverage), publish to PyPI / npm, then the claim becomes accurate. Engineering ticket P1-10 in the roadmap covers this.

Recommendation: Option 1 now, follow with Option 2 — gives marketing an honest claim while engineering catches up.

### Edit C — OC-3 99.99% SLA

The current architecture (single Postgres, single app instance) cannot achieve 99.99%. Three options:

- **Option 1:** Downgrade the claim to **"target 99.9% uptime"** until the platform work in P2-14 ships.
- **Option 2:** Remove the SLA claim entirely, replace with "production-grade availability" or similar.
- **Option 3:** Commit to the SLA on a future timeline (e.g., "99.99% SLA effective Q4 2026 upon completion of multi-AZ deployment").

Recommendation: Option 1 now. It's honest, defensible, and gives the engineering team a concrete target. Update to 99.99% when P2-14 closes.

## Acceptance criteria

For the human reviewer:

1. Marketing site no longer says "ML-driven" without qualification.
2. Marketing site either (a) says "OpenAPI / generate clients in any language" OR (b) publishes one or more actual SDKs.
3. SLA claim is either downgraded or made conditional.
4. Change is reflected in customer-facing contracts, MSAs, and any sales decks within 30 days.

## Invariants

- I1. The remediation graph does not modify any file in this repo for OC-1/2/3. The graph's only output for this item is the entry in `docs/human-review-queue.md`.

## Tests

None applicable. This is external content.

## Rollback

N/A — graph does not apply.

## Risks

- **R1.** If marketing pushes back on accuracy edits, escalate to legal/compliance: making accuracy claims about ML / SDKs / SLAs to regulated counterparties carries FTC and contract-fraud exposure.
- **R2.** Sales pipeline may have signed agreements referencing the current claims. Audit those contracts before changing the site (sales engineering / legal should drive the audit).
