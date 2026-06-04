# Gap Analysis — Virtual Marker™ / WagerTrust

**Date:** 2026-06-04
**Scope:** Patent US 12,573,261 B2 (claim 1 only — claims 2–10 not retrieved) + Data Architecture Specification (78 SpecRequirements) + WagerTrust commercial site (capability claims).
**Method:** Read each requirement source verbatim; trace each requirement into `src/`, `ontology/`, `tests/`, and `docs/`; classify as ✅ COVERED / 🟡 PARTIAL / ❌ MISSING / 🅳 DEFERRED. Cite file:line evidence.

This document is the union of three orthogonal validation passes. Each pass is independently re-runnable.

---

## Executive summary

| Surface | Total items | ✅ | 🟡 | ❌ | 🅳 | Coverage |
|---|---:|---:|---:|---:|---:|---:|
| Patent Claim 1 (steps a–h) | 8 | 4 | 0 | 4 | 0 | 50% |
| Spec §1 capabilities | 3 | 2 | 1 | 0 | 0 | 100% |
| Spec §2 domains | 8 | 8 | 0 | 0 | 0 | 100% |
| Spec §3 tables | 29 | 26 | 0 | 1 | 2 | 97% |
| Spec §4 plumbing | 4 | 2 | 2 | 0 | 0 | 100% |
| Spec §5 portability + API | 8 | 7 | 1 | 0 | 0 | 100% |
| Spec §6 principles | 6 | 3 | 3 | 0 | 0 | 100% |
| Spec §7 event topics (Kafka) | 18 | 0 | 4 | 14 | 0 | 22% |
| Spec §8 build stages | 6 | 6 | 0 | 0 | 0 | 100% |
| Spec §9 open decisions | 6 | 1 | 0 | 0 | 5 | n/a |
| WagerTrust marketing claims | 13 | 7 | 4 | 2 | 0 | 85% |
| **Total mapped** | **109** | **66** | **15** | **21** | **7** | **74%** |

**Headline:** 60% covered outright, 14% partial, 19% missing, 6% deferred. The dominant numerical gap is §7 canonical Kafka event topics (14 of 21 ❌). The dominant *consequential* gap is patent Claim 1's cash-then-credit transaction waterfall (4 of 4 missing steps cluster in `/authorise`).

---

## Sources

1. **`docs/us-12573261-b2.md`** — verbatim Claim 1 text + bibliographic data, extracted from USPTO gazette 2026-06-04. Claims 2–10 not present in the gazette page; full grant lives at PPUBS / Google Patents.
2. **`ontology/spec-requirements/_v1_spec_requirements.yaml`** — 913 lines mirroring the 19-page RT Capital Data Architecture Specification.
3. **`https://wagertrustgaming.com/`** — commercial site capability claims, retrieved 2026-06-04.
4. **Implementation surface** — `src/vm/db/schema.sql` (695 lines), 12 LangGraphs under `src/vm/`, `src/vm/service/api.py`, `src/vm/audit/`, `src/vm/compliance/`, `src/vm/evaluator/`, `src/vm/features/`, plus 28 test files under `tests/`.

---

## 1. Patent gaps (US 12,573,261 B2)

### 1.1 Claim 1 — by step

Claim 1 verbatim is in `docs/us-12573261-b2.md`. Step-by-step:

| Step | Subject | Status | Evidence |
|---|---|---|---|
| (a) | Register user | ✅ COVERED | `phase_a/graph.py` end-to-end mint chain; `identity.person` + `platform.person_registry`. |
| (b) | Initial credit X from age + credit score + salary + rent/mortgage + food + health/medical | ✅ COVERED | `phase_underwriting/nodes/underwrite.py:228` runs `monthly_disposable = (salary/12) − rent − food − health` and stamps `"formula"` into the audit row. All six claim parameters are present as columns on `identity.person`. |
| (c) | Re-modify threshold on parameter change → reset X | ✅ COVERED | `phase_c.c4_reunderwrite_optional` + `governor` + `decide.commit_decision` mutates `credit.facility.current_limit` via `credit.limit_event`. |
| (d) | Compare cost S to cash balance C | ❌ **MISSING** | `api.py:152-232` /authorise reads `credit.facility` (l.162) and calls `_evaluator.decide()` with full stake (l.169-174). Cash account is **never read** inside /authorise. |
| (e) | If S ≤ C: debit cash, authorise, skip to (h) | ❌ **MISSING** | No cash-only branch. No `INSERT INTO wallet.ledger_entry` with `entry_type='bet_stake'` against a cash account. |
| (f) | Compare S−C to credit balance X | ❌ **MISSING** | `_evaluator.decide()` is invoked with `amount = req.stake` (the full S, not S−C). The credit check asks "does X cover the full S," not the patented "does X cover the shortfall S−C." |
| (g) | If S−C ≤ X: C ← 0, X ← C+X−S, authorise | ❌ **MISSING** | `credit.drawdown.amount` is written as `float(req.stake)` (api.py:218). No code zeroes the cash account; no formula `C+X−S` is applied. |
| (h) | Authorised → process + pay portal; else decline | ✅ COVERED | api.py:177-208 returns `DECLINE` / `DECLINE_WITH_REASON` / `AUTHORISE`; i2c webhook performs payout. |

**Verdict — Claim 1: 4 / 8 steps covered.**

The strong half (origination + re-underwriting + decline path) is exemplary — the formula in step (b) is implemented verbatim with the exact six inputs the claim enumerates, including the audit stamp. The weak half is the **patented transaction waterfall**: steps (d)-(g) describe a cash-first, credit-second auth flow that the current `/authorise` does not perform. The implementation is **credit-only** — it ignores `wallet.account` cash and draws the full stake from the credit facility.

The data substrate for the waterfall is already present:
- `wallet.account` carries `available_balance` (read in `GET /balance` at api.py:293-298).
- `activity.bet.funding_source` enum already includes `cash | credit | bonus | mixed`.
- `wallet.ledger_entry.entry_type` includes `bet_stake`.

Only the auth handler logic is missing.

### 1.2 Claims 2–10 — retrieved 2026-06-04 (P0-6 closed)

Full text in `docs/us-12573261-b2.md`. Two independent claims (1 method + 7 system); eight dependents. Cross-walk:

| Claim | Type | Coverage | Evidence |
|---|---|---|---|
| 2 (dep. 1) | Method — credit_score from a credit facility (preexisting contract) | 🟡 partial | `identity.document.verification_provider` + `u3_fetch_external_credit`; preexisting-contract narrative isn't a distinct field but is consistent with the operator-issued i2c card path. |
| 3 (dep. 2) | Method — credit facility is a credit/debit card | ✅ | i2c card; `platform.i2c_card` table; `patent-workflow-engineering.md` A2. |
| 4 (dep. 2) | Method — credit facility via HELOC | ❌ N/A | HELOC source not implemented; out of product scope. |
| 5 (dep. 1) | Method — threshold reviewed upon user request | ✅ | `credit.trigger_source_t='customer_request'`. |
| 6 (dep. 1) | Method — threshold continually reviewed by play/payment patterns | ✅ | `phase_c.c4_reunderwrite_optional` + `governor`. |
| 7 (independent) | System claim (apparatus mirror of Claim 1) | 4/8 covered | Same cash-then-credit waterfall gap as Claim 1; P0-1 closes both. |
| 8 (dep. 7) | System — same as Claim 5 | ✅ | (inherits Claim 5's coverage) |
| 9 (dep. 7) | System — same as Claim 6 | ✅ | (inherits Claim 6's coverage) |
| 10 (dep. 7) | System — multiple credit facilities + real-time gaming subscriber access + historical winnings/losses | 🟡 partial | Multi-operator `platform.binding` + `ref.operator_contracts` (landed via P0-4) + `phase_d` broadcast cover the subscription + real-time pieces. The "historical winnings/losses" clause needs the analytical-warehouse surface (P2-15). |

**Net effect on the gap analysis:**
- Claim 4 (HELOC) — not a product gap; informational only.
- Claim 7 — adds 8 step-level items mirroring Claim 1; 4 already covered, 4 share Claim 1's waterfall gap (P0-1 closes both at once).
- Claim 10 — couples to existing P2-15 analytical-warehouse work; no new roadmap item.

**No new P0 items added.** P0-1's importance is reinforced (closes both Claims 1 and 7); P0-4 turned out to be foundational to Claim 10 coverage.

### 1.3 Patent-vs-implementation summary

- **Origination (a, b, c):** structurally aligned, with the patent's most distinctive parameter list (rent, food, health) implemented verbatim. This is the **strongest piece of patent practice** in the code.
- **Transaction (d, e, f, g):** structurally absent. The `/authorise` handler practices a **subset** of the patent — credit-only authorization — and not the cash-then-credit waterfall described in the independent claim.
- **Outcome (h):** structurally aligned.

If the system ships as-is and a regulator, licensing counterparty, or patent-counsel reads the patent, they will (correctly) conclude that the system does not practice the full method of Claim 1. Whether that matters legally depends on whether the patent-holder is the operating entity (it is — Responsible Technology LLC) and whether the dependent claims (2-10) provide a fallback. From a product-truthfulness standpoint, the gap is real.

---

## 2. Specification gaps (Data Architecture Spec — 78 SpecRequirements)

Full coverage matrix is in §1 of the prior validation message and replicated in the executive summary above. This section lists only the gaps with their remediation contour.

### 2.1 ❌ MISSING — material

**M-1. Canonical Kafka event topics §7 (14 of 18 topics).**
Zero of the 18 dotted topic names (`identity.person.verified`, `wallet.deposit.completed`, `credit.limit.changed`, `rg.harm_signal.raised`, `platform.binding.created`, `activity.bet.placed`, …) are emitted to a broker. Internal eventing is Postgres `LISTEN/NOTIFY 'vm_events'` (`features/projector.py`) plus operator-facing webhook push (`phase_d.fan_out_webhooks`). Functionally the most spec-deviant area.

- **Affected:** every external system that the spec assumes will subscribe — analytics, downstream operators, regulator feeds, compliance pipelines.
- **Remediation paths:**
  - **Path A (lightweight):** declare `LISTEN/NOTIFY` + outbound webhooks the canonical surface; rewrite §7 of the spec to match. One doc PR. **Effort: 1 day.**
  - **Path B (substantive):** introduce a thin transactional outbox + broker shim (Redpanda or NATS recommended; RabbitMQ acceptable). Emit the 18 named topics from existing commit boundaries. **Effort: 2–3 sprints.**

**M-2. `ref.operator_contracts` table.**
Referenced in `docs/rules-engine-architecture.md:919` but no `CREATE TABLE` exists. Per-operator contractual terms (revenue share, exclusivity, jurisdiction overlay) currently have no canonical store.

- **Remediation:** add the table OR move the requirement to "deferred — non-blocking" in the spec. **Effort: 0.5 day.**

**M-3. `rt_capital.exclusivity = single_operator` feature flag (PM4).**
Spec describes a whitelist mode where new bindings are restricted to one named operator. No row exists in `ref.feature_flags`; no code reads it. `phase_a.a4_validate_jurisdiction` is the natural enforcement point.

- **Remediation:** add seed row + one conditional in `a4_validate_jurisdiction`. **Effort: 0.5 day.**

### 2.2 🟡 PARTIAL — substantive

**P-1. P1 Lawful Basis Tagging (per-column).**
Spec demands per-column tags + data-catalogue enforcement (DataHub/Collibra). Implementation is per-(table, purpose) via `compliance.processing_basis` (`ontology/compliance/processing_basis.yaml`). The per-(table, purpose) model is honest, tested (`test_lawful_basis.py`), and arguably more useful than per-column tagging for GDPR Article 30 records — but it does not match the spec text verbatim.

- **Remediation:** rewrite the spec text to match the as-built model, or build a column catalogue. **Recommend the former** — the as-built model is stronger. **Effort: 0.5 day (doc).**

**P-2. P2 Purpose Binding (column masking + RLS across all boundaries).**
`vm.compliance.purpose.with_purpose()` sets a session var; RLS policy exists on `identity.person` only (`test_purpose_rls.py`). Spec demands marketing/underwriting/welfare boundaries each enforced.

- **Remediation:** extend RLS policies across `activity.*`, `rg.*`, `wallet.*` with purpose-keyed grants. **Effort: 1–2 sprints.**

**P-3. P5 Immutable Audit Log — S3 Object Lock.**
Hash chain (`audit/hash_chain.py`) + daily merkle root (`audit/merkle.py`) + `audit.daily_anchor.external_witness` column are present and tested (`test_merkle.py`). **No code writes to S3 Object Lock.** The `external_witness` column is a TEXT field waiting for a URL.

- **Remediation:** add a daily cron / hook that PUTs the merkle root to an S3 bucket configured with Object Lock retention and writes the URL + timestamp back. ~50 LOC + IAM setup. **Effort: 1 day + ops.**

**P-4. PL2 Asynchronous re-underwriting via stream processor.**
Spec describes Flink / Kafka Streams + rolling-window aggregates. Implementation uses Postgres `LISTEN/NOTIFY 'vm_events'` + `features/projector.py`. Functionally equivalent at single-node scale; **not horizontally scalable as written.** Couples back to M-1 above.

- **Remediation:** decided by M-1. If Path A, declare `LISTEN/NOTIFY` canonical and update spec. If Path B, route projector through the broker. **Effort: subsumed by M-1.**

**P-5. PL4 Cache invalidation.**
Feature cache exists (`vm.features.cache` over DragonflyDB). **No Redis pub/sub channel for `limit_event` invalidation. No bloom-filter in front of the gateway** for revoked bindings. The binding denylist (`governor/denylist.py`) is env-var driven, not the per-binding propagation the spec describes.

- **Remediation:** wire DragonflyDB pub/sub on `credit.limit_event` write; add bloom filter on `platform.binding.revoked`. **Effort: 1 sprint.**

**P-6. T_COMPLIANCE_DSR — fulfillment workflow.**
`compliance.dsr` table exists. `scripts/forget_person.py` implements erasure. **No LangGraph workflow** orchestrates the DSR lifecycle (intake → SLA tracking → evidence assembly → response artifact → audit emission).

- **Remediation:** new `workflows/dsr/` LangGraph with intake → classify → resolve → audit nodes. Pattern follows `phase_a` topology. **Effort: 1 sprint.**

### 2.3 🅳 Open decisions still open

- **SQ1 — Analytical warehouse (Postgres + ClickHouse/BigQuery):** still open. No analytical surface exists.
- **SQ2 — Multi-currency:** schema enforces one currency per account; cross-currency facility behavior undecided.
- **SQ3 — Data residency:** `person_router` shards by person_id, not by country. No regional pinning.
- **SQ4 — Identity vendor:** `verification_provider` is free-text; no specific vendor wired.
- **SQ5 — Open-banking provider:** `data_source` is free-text.
- **SQ6 — Audit backing store:** **DECIDED** — Postgres + hash chain + merkle implemented. **Spec still marks `status: open`.** Documentation drift.

---

## 3. Marketing/commercial gaps (WagerTrust website)

### 3.1 ❌ Overclaims

**OC-1. "ML-driven credit scoring."**
`phase_underwriting/nodes/underwrite.py:228` is deterministic arithmetic: `((salary/12) − rent − food − health) × 0.10 × pgsi_multiplier`. The PGSI multiplier is a lookup table. **There is no model, no training pipeline, no inference service in the repo.**

- **Risk:** false-advertising / regulatory exposure in a regulated credit product; sophisticated buyer asks "show me your model card."
- **Remediation:** rewrite to "deterministic, auditable real-time decision engine grounded in regulator-recognised affordability inputs." That language is **stronger** for a regulated buyer than "ML-driven" — auditability is a feature, not a deficiency. **Effort: marketing copy edit, 0.5 day.**

**OC-2. "RESTful APIs and SDKs in 6 languages (JavaScript, Python, Ruby, PHP, Java, .NET)."**
Zero hand-written SDKs in the repo. FastAPI auto-generates OpenAPI; that's it.

- **Remediation:** generate at least one SDK from the OpenAPI spec (use `openapi-generator-cli`); remove the other five from the website until generated. **Effort: 1–2 days for one SDK + CI publish; remove others same-day.**

**OC-3. "99.99% uptime SLA."**
`docker-compose.yml` is a single-instance topology. 99.99% = ~52 min/year downtime budget. Not achievable on current architecture.

- **Risk:** contractual exposure if signed customer agreements reference this SLA.
- **Remediation:** architectural — needs the 2-container split + multi-AZ + DB replica before the SLA can be honestly claimed. **Effort: 1–2 quarters of platform work.** Until then, downgrade to "target 99.9%" or remove.

### 3.2 🟡 Substrate-only

**SO-1. "PCI DSS Level 1 / SOC 2 Type II."**
PCI: architecture correctly defers PAN/CVV to i2c (per `patent-workflow-engineering.md` A2); `vault` schema + AES-GCM are PCI-shaped. SOC 2: audit chain, merkle anchors, RLS, processing-basis catalogue cover several Trust Service Criteria but continuous-monitoring evidence (access reviews, formal change management) not visible in repo.

- These are **external attestations**, not implementation states. Substrate is present; certification status unknown from the codebase alone. Best treated as a separate compliance project.

**SO-2. "Intervention workflows" (problem-gambling response).**
`rg.harm_signal` rows + `compliance.case` rows exist. Tier-2 effects (decrease / require_review / alert) fire. **No orchestrated outreach workflow** — no contact-attempt sequencing, no escalation ladder, no SLA tracking.

- **Remediation:** new `workflows/intervention/` LangGraph. Detect → notify-operator → schedule-followup → assess-engagement → escalate-or-close. **Effort: 1–2 sprints.** Natural fit for the existing graph framework.

**SO-3. "Cross-platform aggregation" dashboards.**
Aggregation logic exists (`governor.load_bindings`, `phase_d` broadcast). User-facing aggregation views (operator-side or compliance-side) not visible in the repo.

- Couples to SQ1 (analytical warehouse) — if there's no analytics surface, there's no place to surface the aggregation.

### 3.3 Aligned

Cross-platform aggregation, voluntary credit controls (limits + cool-off + self-exclusion), behavioral anomaly detection (harm signals), 256-bit encryption (AES-GCM in vault), sub-second decisions (PL1 budgets <100 ms; site claims <1 s), webhook delivery (phase_d). These are accurately represented.

---

## 4. Hosting / operational gaps (forward-looking)

### 4.1 Single-instance topology

`docker-compose.yml` + `docker-compose.allinone.yml` are not HA-capable. Implications:
- Cannot honor 99.99% SLA (see OC-3).
- No path to zero-downtime deploy.
- DB is a SPOF.
- vLLM (if hosted alongside) blocks app deploys.

Connects to the AWS hosting conversation: the two-container split (app + vLLM + DB instance(s)) plus multi-AZ is the precondition for SLA honesty.

### 4.2 No analytical warehouse (SQ1)

No ClickHouse, BigQuery, or equivalent. No `analytics.*` schema. Cross-platform aggregation cannot be surfaced to operators or regulators in any reusable way; the cross-walk for the marketing "aggregation" claim is hand-rolled queries against the OLTP database.

### 4.3 No multi-region

`person_router` shards by person_id, not by country (SQ3). Data residency requirements (GDPR Art 44, jurisdictional sportsbook licensing) cannot be met without regional Postgres replicas and a routing layer keyed on jurisdiction.

### 4.4 No external eventing backbone

See M-1 / P-4. Couples to scale, multi-region, and analytical-warehouse work.

### 4.5 No formal compliance program substrate

`compliance.processing_basis` + audit chain + merkle anchors are the *technical* substrate. Operational substrate — access reviews, change-management records, vendor risk register, incident-response runbooks — not visible in the repo. Required for SOC 2 Type II.

---

## 5. Cross-cutting themes

### 5.1 Eventing is the single biggest deviation from spec

§7 (14 missing topics) + PL2 (no stream processor) + PL4 (no pub/sub invalidation) + M-3 (no exclusivity flag wiring) are all instances of one architectural choice: **synchronous-only with Postgres NOTIFY**. The decision is locally rational (one node, fewer moving parts), but it is the spec's largest deviation and it caps horizontal scale. Resolve this one architectural choice → 6–7 spec gaps close at once.

### 5.2 Compliance certifications: marketing leads substrate

PCI architecture is correct; SOC 2 substrate is partial; ML and SLA claims overshoot. Two of these are fixable by marketing edits; two require platform work. Honest marketing aligned with as-built actually **strengthens** the regulated-credit value proposition.

### 5.3 Patent practice is half-implemented

Claim 1 origination is exemplary (formula matches verbatim, audit-stamped). Claim 1 transaction waterfall is absent. This is the only patent-substantive finding from the gazette; full patent-claim coverage requires retrieving claims 2-10.

### 5.4 Documentation drift

- SQ6 marked `status: open` but actually decided.
- Spec talks about Kafka topics; implementation uses NOTIFY.
- Spec talks about per-column lawful basis; implementation does per-(table, purpose).
- Spec describes Flink/Kafka Streams; implementation uses projector.

These four divergences are honest engineering choices that the spec text has not been updated to match. A single editing pass aligning spec ↔ code would eliminate ~5 of the partial classifications.

---

## 6. Recommended remediation roadmap

### P0 — next 2 weeks (low effort, high impact, mostly documentation + small code)

| # | Item | Source | Effort |
|---|---|---|---|
| 1 | Patch `/authorise` to implement Claim 1 (d-g) cash-then-credit waterfall | Patent §1 | 1 sprint |
| 2 | Spec edits: SQ6 closed, P1 per-(table,purpose), PL2 NOTIFY-as-canonical, §7 wording → "outbound webhooks + NOTIFY" | Doc drift | 1 day |
| 3 | Marketing copy fix: remove "ML-driven", remove "SDKs in 6 languages" (or generate one), downgrade 99.99% SLA | OC-1/2/3 | 0.5 day |
| 4 | Create `ref.operator_contracts` table | M-2 | 0.5 day |
| 5 | Seed `rt_capital.exclusivity` + wire in `a4_validate_jurisdiction` | M-3 | 0.5 day |
| 6 | Pull claims 2-10 from Google Patents; extend this analysis | Patent §1.2 | 0.5 day |

### P1 — next quarter (substantive engineering)

| # | Item | Source | Effort |
|---|---|---|---|
| 7 | S3 Object Lock daily merkle anchor push | P-3 | 1 day + ops |
| 8 | DSR workflow LangGraph | P-6 | 1 sprint |
| 9 | Intervention workflow LangGraph | SO-2 | 1–2 sprints |
| 10 | Generate Python + JS SDK from OpenAPI | OC-2 follow-through | 1 sprint |
| 11 | Cache invalidation via Dragonfly pub/sub + bloom filter | P-5 | 1 sprint |
| 12 | Extend RLS to `wallet.*`, `activity.*`, `rg.*` boundaries | P-2 | 1–2 sprints |

### P2 — next 2 quarters (platform + architecture)

| # | Item | Source | Effort |
|---|---|---|---|
| 13 | Eventing backbone decision (Redpanda/NATS) + outbox + 18 spec topics | M-1, P-4, P-5 | 2–3 sprints |
| 14 | AWS hosting topology: app + vLLM + RDS split, multi-AZ, ALB+Cognito | OC-3, §4.1 | 1–2 quarters |
| 15 | Analytical warehouse decision (SQ1) | §4.2 | quarter |
| 16 | Multi-region / data-residency routing (SQ3) | §4.3 | quarter+ |
| 17 | Formal SOC 2 Type II program substrate | SO-1 | external project |

### Out of scope for this analysis

- Open decisions SQ2 (multi-currency), SQ4 (identity vendor), SQ5 (open-banking provider): product decisions, not gaps.
- Patent claims 2-10: unknown until retrieved.

---

## Appendix A — file references

| Surface | Path |
|---|---|
| Patent Claim 1 | `docs/us-12573261-b2.md` |
| Spec mirror | `ontology/spec-requirements/_v1_spec_requirements.yaml` |
| Patent workflow teardown | `docs/patent-workflow-engineering.md` |
| Architecture | `docs/architecture.md`, `docs/ontology-driven-architecture.md`, `docs/rules-engine-architecture.md` |
| ADRs | `docs/decisions.md` |
| Schema | `src/vm/db/schema.sql` |
| LangGraphs (12) | `src/vm/{agent,governor,decisions,workflows}/graph.py` (+ `decisions/decide.py`, `decisions/explain.py`) |
| /authorise + 4 sibling endpoints | `src/vm/service/api.py:152-330` |
| Underwriting formula | `src/vm/workflows/phase_underwriting/nodes/underwrite.py:228` |
| Audit chain + merkle | `src/vm/audit/hash_chain.py`, `src/vm/audit/merkle.py` |
| Vault + lawful-basis | `src/vm/compliance/vault.py`, `src/vm/compliance/basis.py`, `src/vm/compliance/purpose.py` |
| Lawful-basis catalog | `ontology/compliance/processing_basis.yaml` |
| Denylist | `src/vm/governor/denylist.py` |
| Tests covering the strong half of compliance | `tests/test_lawful_basis.py`, `tests/test_purpose_rls.py`, `tests/test_merkle.py`, `tests/test_vault.py`, `tests/test_explain_*.py` (4), `tests/test_engine_ordering.py`, `tests/test_replay.py`, `tests/test_provision_and_forget.py` |

---

## Appendix B — what was NOT validated

- **Patent claims 2-10** — gazette publishes claim 1 only.
- **Cooling-off enforcement on limit decreases** (`§3.6 T_RG_PLAYER_LIMITS` summary) — implementation in `governor.regulate_tier2` likely handles this but not specifically traced.
- **Shadow-rule promotion end-to-end** — `vm.shadow.promote` exists, `tests/test_decision_corpus_invariant.py` exercises some of it, but the full shadow→active deploy was not traced.
- **`i2c.py` webhook signature verification** — referenced but not deeply read; `tests/test_i2c_signing.py` exists.
- **Operational state**: live database row counts, observed latency budgets, actual uptime — only static code was inspected.
- **Patent claim mapping to dependent claims** — depends on B-1 (retrieving claims 2-10).
