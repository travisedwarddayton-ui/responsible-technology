# Virtual Marker™ — Architectural Description

**Status:** Draft v0.4 · 2026-05-13 · supersedes v0.3 · adds the per-person-database data-model amendment via ADR-017. v0.3 resolutions (ADR-016 — language, decision response wording, explain endpoint path) remain in force. Ontology layer integration (originally scoped for v0.3) is still pending — see `ontology-driven-architecture.md` v0.1.

> **v0.4 amendment header (2026-05-13, see ADR-017):**
>
> **§9 data model — one Postgres database per person.** The substrate is partitioned along the privacy axis: each Person gets a dedicated database `vm_person_<uuid>` holding their identity/wallet/credit/activity/rg/audit rows; the four shared catalogues (Rule library, Feature catalogue, Operator registry, Jurisdiction registry) live in a single `vm_platform` database. Right-to-delete is `DROP DATABASE vm_person_<uuid>` — atomic, terminal, no fragments. Purpose Binding (VM §6.2) is enforced topologically (no shared connection can JOIN across persons), not by RLS convention. The `:Concept` layer declares `scope: person | platform` at the YAML source (`ontology/concepts/*.yaml`) and persists it on the FalkorDB node; the future `PersonRouter` resolves `${person_id}` into the database name at request entry. Migrations fan out per-person; the `sha256` immutability check holds per-DB.
>
> Person-scoped concepts (7): Person, CreditFacility, LimitEvent, Drawdown, Binding, RiskSignal, ComplianceCase.
> Platform-scoped concepts (4): Rule, Feature, Operator, Jurisdiction.
>
> §9.3 (Crypto-shredding / Right-to-be-forgotten) and §6.6 (Data Minimisation) are the load-bearing requirements. The v0.3 §9 prose below is preserved for historical context; treat this amendment as the authoritative current state on data-model partitioning. Runtime mechanics (PersonRouter, per-person migration runner, connection pool sizing) ship in a follow-up commit; this amendment fixes the specification.
>
> ---
>
> **v0.3 amendment header (2026-05-13, see ADR-016):**
>
> 1. **§8 language:** v1 is implemented in **Python** (FastAPI + psycopg + langgraph), not Go as the v0.2 prose said. The "single Go service" framing was the original intent; Python was adopted during build. The latency budget (§3, ~50ms in-VM) is still the operative constraint; if Python profiling later forces a service peel-off, Go for the credit-engine slice remains on the table per §8's microservices-only-if-forced clause.
>
> 2. **§3 decision response contract:** the third state is **`DECLINE_WITH_REASON`**, not `AUTHORISE_WITH_REASON`. Aligns with VM engagement brief §3. The underlying action on this branch is still an authorise (the bet clears); the wording conveys "there is a reason the operator must surface."
>
> 3. **§10 explain endpoint path:** canonical is `POST /v1/decisions/{event_id}/explain` (shipped commit 2). The audit-shaped alias `GET /v1/audit/limit-event/{event_id}/explain` is also available — same handler, same response. The bare-prefix path in the original §10 prose (`/audit/...`) is corrected to `/v1/audit/...` for API consistency.
>
> The body below is preserved as written in v0.2 for historical readability; treat the three amendments above as the authoritative current state on those points.

**Status (v0.2 historical):** Draft v0.2 · 2026-04-27 · supersedes v0.1 · needs v0.3 to fully integrate the ontology layer — see `ontology-driven-architecture.md`
**Subject:** RT Capital Partners — Virtual Marker™ data architecture (RT-specific deployment)
**Companion spec:** "Virtual Marker™ — RT Capital Partners — Data
Architecture Specification" (eight-domain spec)
**Companion design:** `ontology-driven-architecture.md` v0.1 — describes the **portable ontology layer** that makes the design below one of many possible deployments
**Patent:** US 12,573,261 B2 (Mar 10, 2026)
**Posture:** Early-stage, US-based, buyers ready. **Ship-fast v1 in ~90 days.**
**Diagrams:** `docs/diagrams/` — see especially `02-control-loop` and `04-hot-path-sequence` for this doc.

> **Important strategic context** (added 2026-04-27 after v0.2 was first written): Virtual Marker is positioned as a **portable ontology-driven decisioning overlay**, not a bespoke i2c+Postgres build. FalkorDB holds the canonical ontology; substrate adapters discover and map any underlying database; agents reason against the ontology, not against tables. RT's i2c+Postgres deployment described below is **one instantiation** of the ontology, not the architecture itself. v1 ships the ontology layer (FalkorDB + 11 :Concept nodes + the `PostgresAdapter`) alongside RT's deployment, so subsequent customer adapters are incremental work. **Read `ontology-driven-architecture.md` first; then read this doc as the RT-specific instantiation detail.**

---

## 1. The Problem in One Sentence

> Build a database system that, for any verified bettor on any onboarded
> US gaming operator, computes in real time how much they are permitted to
> wager — and auditably enforces it — given their current risk and spend
> signals.

The system has to answer one question, very fast, all the time:

> *"How much credit is this person allowed to draw, right now, on this
> operator, for this transaction?"*

This is the only question that matters in v1. Everything else exists to
make that question answerable, enforceable, and defensible to a US gaming
regulator.

---

## 2. The Platform Substrate — i2c Inc.

Virtual Marker is built on **i2c Inc.** as the issuer-processor. This is
not an integration; it is the substrate. i2c does the heavy lifting on
payments; Virtual Marker is a **decisioning brain that sits on top**.

**What i2c owns** (we do not duplicate any of this):
- Card / credential issuance (one Visa or Mastercard per person — the
  portable credential the patent claims)
- Authorization processing across the card network
- The card-account ledger and transaction log (their books of record)
- Real-time auth-decisioning webhook (how i2c asks us "approve or
  decline?" on every charge)
- KYC orchestration via Onfido / Jumio / Veriff
- Built-in fraud engine (250+ rules, real-time scoring)
- Settlement, chargebacks, dispute handling
- Network compliance (Visa/Mastercard rules, 3DS, SCA)
- PCI scope (i2c holds cardholder data; we stay out of PCI DSS)

**What Virtual Marker owns** (the value-add layer):
- The **person master** (`identity.person`) with stable cross-operator
  `person_id`
- The **credit facility** (`credit.facility`) — a Virtual Marker
  construct, not an i2c construct; this is what makes us different from
  any other prepaid card
- The **responsible-gambling rules engine** (`credit.rule`) — distinct
  from i2c's fraud rules; ours encodes affordability, harm patterns,
  cross-operator exposure
- The **feature store** — RG features that i2c does not compute
- The **audit log of WHY decisions were made** (`credit.limit_event`) —
  i2c logs WHAT happened (auth approved at $X), we log WHY (rule R fired
  because affordability score breached threshold)
- The **agent layer** (deferred to Phase 2)
- The **operator-facing surface** (which operators are authorised, what
  events get sent to them)

**Precedent:** Sightline Payments built the first US-gaming payments
ecosystem on this exact stack pattern (i2c processor + Cross River BIN
sponsor). The pattern is regulator-tested in US gaming.

**Default BIN sponsor:** Cross River Bank. Confirm during commercial
negotiation.

---

## 3. The Architecture as a Control Loop

```
┌──────────────────┐     ┌────────────────────┐     ┌──────────────────┐
│     SENSORS      │     │      DECISION      │     │     ACTUATOR     │
│  (Feature Store) │ ──▶ │  (Rules + Agents)  │ ──▶ │   (i2c Auth)     │
│                  │     │                    │     │                  │
│  identity        │     │  Tier 1: Hard caps │     │  Approve /       │
│  spend windows   │     │  Tier 2: Rules DSL │     │  decline +       │
│  behaviour       │     │  Tier 3: Agent (P2)│     │  amount          │
│  affordability   │     │                    │     │                  │
│  cross-operator  │     │                    │     │  i2c posts to    │
│  compliance      │     │                    │     │  card ledger     │
└──────────────────┘     └────────────────────┘     └──────────────────┘
         ▲                         │                         │
         │                         ▼                         ▼
         │              ┌────────────────────────────────────────┐
         │              │       AUDIT — VM credit.limit_event    │
         │              │   (every loop iteration; reason_code +  │
         │              │    trigger_source + actor_id)          │
         │              └────────────────────────────────────────┘
         │                                                  │
         └──── i2c webhook 'transaction.posted' ────────────┘
              (closes the loop: VM updates feature store)
```

**The full hot path:**

```
operator POS (e.g. DraftKings checkout)
    → i2c authorization network (network rails)
    → i2c calls VM /decision webhook
        ← VM reads features from DragonflyDB (~5ms)
        ← VM runs Tier 1 (hard limits, ~1ms)
        ← VM runs Tier 2 (declarative rules, ~10ms)
        ← VM responds approve/decline + max_amount
    → i2c authorizes (or declines) on the network
    → i2c posts to its transaction ledger
    → i2c webhooks 'transaction.posted' to VM
        → VM writes credit.drawdown
        → VM updates feature store (rolling windows)
        → VM optionally writes credit.limit_event if rule mutated limit
```

**Latency budget:** total ~50ms end-to-end inside VM, leaving headroom in
i2c's overall auth window (typically 1-2 seconds).

---

## 4. Eight Domains — Mapped onto the Loop

| Spec domain               | v1 ownership                              | v1 scope |
|---------------------------|-------------------------------------------|----------|
| Identity & KYC            | VM master; i2c orchestrates KYC providers | Person, KYC events from i2c, device basics |
| Wallet & Ledger           | i2c (books of record); VM mirrors for analytics | Projection table only — VM does NOT keep its own double-entry ledger |
| Credit Engine             | **VM (the value-add)**                    | facility, **rules-in-graph** (FalkorDB :Rule per ADR-014), limit_event, drawdown |
| Platform Bindings         | VM (operator authorisation registry)      | operator + binding (who can charge against this person) |
| Transactions & Activity   | i2c (source); VM consumes webhooks         | Projection of i2c events into rolling-window features |
| Responsible Play          | VM                                        | Self-exclusion + manual underwriter limits only in v1 |
| Compliance & Audit        | VM (decision audit); i2c (transaction audit) | append-only credit.limit_event + queryable by person_id |
| Reference & Config        | VM                                        | Operators, jurisdictions (single state v1), policy = the rule library |

**Reading the spec through the v1 lens:** half the spec's tables are
either i2c-owned (wallet.account, wallet.ledger_entry, wallet.hold are
i2c's books — we only need a thin projection) or deferred to Phase 2
(most of Responsible Play, Compliance/Audit's case management, Reference
& Config's full policy registry). What stays on the critical path for v1
is roughly section 3.1 (identity.person) and section 3.3 (the Credit
Engine, in full).

---

## 5. The Architectural Keystone: Feature Store

The spec's `credit.rule.condition_json` evaluates "against feature store"
but the spec does not specify what the feature store is. **This is the
gap that has to close first** — the rules engine has nothing to evaluate
without it.

### 5.1 v1 shape (online only)

- **DragonflyDB** (Redis-compatible, predictable tail latency, fewer ops
  than Redis cluster)
- Hosted in the same AWS us-east-1 region as the VM service for sub-ms
  point reads
- Updated by an in-process projection worker that consumes:
  - i2c `transaction.posted` webhooks
  - i2c `auth.requested` webhooks (for in-flight context)
  - i2c KYC verification events
  - VM-internal `credit.limit_event` postings

**Offline feature store deferred to Phase 2** (Parquet on S3 + DuckDB).
v1 doesn't need backtesting; manual underwriter judgment fills the gap.

### 5.2 v1 feature catalogue (~7 features — enough to run real rules)

| Feature                              | Source / formula                                    | Freshness |
|--------------------------------------|-----------------------------------------------------|-----------|
| `kyc_tier`                           | identity.person (i2c KYC events)                    | event-driven |
| `affordability_score`                | identity.person.affordability_score                 | refreshed on KYC tier change + monthly |
| `total_stakes_24h`                   | sum of i2c `transaction.posted` where merchant ∈ gaming | rolling, updated per webhook |
| `total_deposits_24h`                 | sum of i2c `transaction.posted` (load events)       | rolling, updated per webhook |
| `outstanding_balance`                | credit.facility.outstanding_balance (derived from drawdowns - repayments) | event-driven |
| `utilisation_pct`                    | outstanding_balance / current_limit                  | event-driven |
| `active_operators_24h`               | distinct merchant_id in last 24h of transactions    | rolling, updated per webhook |

This is small enough to ship in Phase 1 and rich enough to write 5-10
real responsible-gambling rules against (velocity caps, utilisation
caps, multi-operator concentration caps).

### 5.3 Feature definitions live as code

A YAML catalogue (`features/catalogue.yaml`) declares each feature:
formula, source events, freshness SLA, owner. One canonical answer when
a regulator asks "what is `total_stakes_24h`?"

---

## 6. The Decision Function

Every i2c auth-decisioning webhook runs through tiers in order. First
tier with a definitive outcome wins.

### Tier 1 — Hard limits (deterministic, ~1ms)
- KYC status check (anything other than `verified` → block)
- Self-exclusion check (active exclusion → block)
- Sanctions / PEP override
- US-state jurisdictional cap (per-state max)
- Hard freeze flag on the facility

Pure functions of anchor state. No feature store reads.

### Tier 2 — Declarative rules **in FalkorDB graph** (~10ms) · ADR-014

**Architectural choice (per ADR-014):** rules live as `:Rule` nodes in
**FalkorDB**, not as `jsonb` rows in Postgres. Each `:Rule` carries:
- `condition_dsl` and `action_dsl` (small expression-language strings —
  compiled into bytecode/closures at deploy time)
- typed edges to `:Concept` nodes: `READS` (which features the rule
  consumes), `MUTATES` (which concept the rule changes), `CARRIES`
  (`:ReasonCode` for adverse-action notices), `GOVERNED_BY`
  (`:Jurisdiction` policy bundle)
- a `voyage_embedding (vecf32(1024))` so Tier-3 agents can retrieve
  applicable rules via semantic recall (GraphRAG)

**Why this matters (the explainability story):**
- ECOA § 1002.9 adverse-action notices cite the rule that fired *as a
  graph identity* (`:Rule[name='affordability_low_block']`), not as a
  magic string. The principal-factor narrative comes from the linked
  `:ReasonCode.regulator_facing_narrative` — a single source of truth.
- "Why was this limit reduced?" is answered by **Cypher one-liner**:
  `MATCH (le:LimitEvent {id: $X}) -[:TRIGGERED_BY]→ (r:Rule)
  -[:READS]→ (c:Concept) -[:CARRIES]→ (rc:ReasonCode) RETURN ...`
  plus the historical feature values at the decision time. Mechanical;
  not LLM-generated.
- Adding a rule = adding a graph node + edges + a YAML file in
  `ontology/rules/<name>.yaml` (per ADR-013 YAML-as-source).
  No code changes, no schema migration.

**Hot-path performance:**
- FalkorDB is the **source of truth**, not the hot-path read store.
- A compiled-rules cache lives in DragonflyDB
  (`compiled-rules:<jurisdiction>:<version>`), refreshed on `:Rule`
  version bumps via the FalkorDB outbox notification.
- The Tier-2 evaluator on the auth-decisioning hot path reads compiled
  closures from DragonflyDB — **never traverses FalkorDB live**.
- Graph traversal happens at deploy time, audit time, and agent
  reasoning time — *not* on the auth-decisioning path.

**Open question** (`oq-falkordb-rule-latency`): empirical P99 latency
benchmark of compiled-cache hot-path evaluation. Target: ~10ms.
**Blocks pilot launch (Days 76–90), not earlier development.**

**Initial v1 rule library** (5 rules, seeded as `:Rule` nodes in the
`responsible-technology` workspace, all overridable by the manual
underwriter):

| `:Rule` node | `READS` (Feature) | `MUTATES` | `CARRIES` (ReasonCode) |
|---|---|---|---|
| `velocity_24h_cap` | `total_stakes_24h`, `declared_income_band_midpoint` | `CreditFacility` | `VELOCITY_SPIKE` |
| `utilisation_85_freeze` | `utilisation_pct` | `CreditFacility` | `UTILISATION_HIGH` |
| `affordability_low_block` | `affordability_score` | `CreditFacility` | `AFFORD_BREACH` |
| `concentration_single_operator` | `active_operators_24h`, `total_stakes_24h` | (flag-only) | `CONCENTRATION_HIGH` |
| `kyc_expiring_soon` | `Person.kyc_expires_at` | `CreditFacility` | `KYC_EXPIRING_SOON` |

All five are seeded; see workspace `responsible-technology` and
`docs/diagrams/08-rules-in-graph` for the full picture.

### Tier 3 — LLM agent (deferred to Phase 2)

**Architectural choice (per ADR-009):** Tier 3 is built on **LangGraph**
— typed `StateGraph`, conditional edges, parallel evaluator nodes, native
human-in-the-loop interrupts, and a **Postgres-backed checkpointer that
doubles as the regulator-friendly audit trail of agent reasoning**. Every
state mutation at every node is persisted, indexed by `agent_run_id`
which is then referenced from `credit.limit_event`. See `agent-flow.md`
for the design (six agents share one canonical pattern), the LangGraph
skeleton, and the `agent.run` schema; see `decisions.md` ADR-009 for the
reasoning + alternatives considered.

In v1, edge cases that don't trigger a rule but feel borderline are
escalated to a **manual underwriter** via a queue (Slack notification +
internal admin UI). The underwriter writes to `credit.limit_event` with
`trigger_source = 'manual_underwriter'`.

The agent layer (Tier 3) is **scope-cut from v1** — added in Phase 2 once
the manual underwriter accumulates enough decision examples (~100) to
give the agent good few-shot context. Phase 2 reserves
`trigger_source = 'llm_agent'` and `'risk_triage_agent'` enum values for
this, so the audit-trail discipline holds from day one even though the
agents themselves arrive later.

### i2c fraud engine runs in parallel
i2c's own 250-rule fraud engine fires on every authorization independently
of VM. **Either i2c OR VM can decline.** i2c handles fraud (stolen card,
unusual merchant, geo anomaly); VM handles responsible-gambling
(affordability, harm patterns, cross-operator exposure). No overlap of
concern.

### The audit-trail discipline
**Every** Tier-1 / Tier-2 / manual-underwriter outcome that mutates
`credit.facility.current_limit` (or that declines a drawdown for VM-side
reasons) writes a `credit.limit_event` with:
- `trigger_source` (enum extension to spec — add `'manual_underwriter'`,
  reserve `'llm_agent'` and `'risk_triage_agent'` for Phase 2)
- `actor_id` (the underwriter UUID or the rule UUID)
- **`rule_id`** — text FK to FalkorDB `:Rule.id` when `trigger_source =
  'rules_engine'`. This is what makes the explainability traversal work
  (per ADR-014 — see §6 Tier 2 and `docs/diagrams/08-rules-in-graph`).
- `reason_code` (from the FalkorDB `:ReasonCode` taxonomy — single
  source of truth for adverse-action factor citations)
- `reason_narrative` (free text — required for manual underwriter,
  auto-generated for rules from the `:Rule` graph traversal)

A regulator asking "why was this person's limit decreased on May 14" gets
the same shape of answer regardless of who/what decided. The reasoning
chain is reconstructable by Cypher one-liner walking
`LimitEvent → TRIGGERED_BY → Rule → READS → Concept → CARRIES → ReasonCode`.

---

## 7. The Event Plane (v1: Postgres outbox; Phase 2: broker)

**v1 deliberately avoids introducing a broker.** All events stay inside
Postgres until we have multi-service / multi-region needs.

Pattern:
- Every domain table has an associated `<domain>_outbox` table
- Domain writes are wrapped in a transaction with the outbox insert
- A goroutine inside the monolith polls the outbox and dispatches to:
  - The feature-store projection worker (in-process channel)
  - i2c webhook acknowledgements (HTTP)
  - The audit projection table
- Postgres `LISTEN`/`NOTIFY` triggers low-latency wake-ups (no polling
  delay)

**This is enough for v1.** Single service, single region, single Postgres
instance. When we add a second service or need cross-region replication,
we introduce **Redpanda** (Kafka-compatible, simpler ops than Kafka) and
move the outbox pattern to a CDC pipeline. Schema registry (Apicurio)
arrives at the same time.

**v1 event types** (all carried in the outbox):
- `identity.person.verified` (consumed from i2c, mirrored)
- `credit.facility.opened`
- `credit.limit.changed`
- `credit.drawdown.requested` / `authorised` / `declined` / `repaid`
- `platform.binding.created` / `revoked`
- `i2c.transaction.posted` (mirrored from i2c webhook)

---

## 8. Service Boundaries (v1: one Go service)

**v1 = a single Go service** containing:
- HTTP handlers for the i2c decisioning webhook + the i2c
  `transaction.posted` webhook + the operator authorisation API + the
  underwriter admin API
- Domain modules: `identity`, `credit`, `platform`, `responsible`,
  `compliance`, `reference` (plus a thin `wallet` projection module)
- Projection workers as goroutines (in-process)
- Connection to Postgres (RDS/Aurora, single AZ in v1, Multi-AZ in Phase 2)
- Connection to DragonflyDB (online feature store + compiled-rules cache)
- Connection to **FalkorDB** (ontology source-of-truth + `:Rule` definitions
  per ADR-014 — read at deploy/audit/agent time, not on the hot path)
- Connection to AWS KMS / Secrets Manager

No microservices in v1. The only thing that might force a split is i2c's
auth-decisioning webhook latency budget — if we can't hit P99 ≤ 200ms
in-monolith, peel `credit-engine` into its own service. Not before.

---

## 9. Cross-Cutting Concerns

### 9.1 US gaming jurisdictional reality
- Single-state launch in v1. **Recommendation: New Jersey (NJDGE)** —
  most mature US online gaming regulator, well-trodden path for
  i2c+Cross River, gives us regulator-quality precedent.
- Per-state policy bundles (NJDGE → NGCB → MGCB → PGCB → ...) are Phase 2.
- Jurisdiction is captured on `identity.person.jurisdiction_code` and
  feeds Tier 1 hard limits.

### 9.2 PII and secrets (US framework)
- We are largely out of PCI DSS scope because i2c holds cardholder data.
- US data-privacy: CCPA (California), state-specific laws as we expand.
- No GDPR concern in v1 (US-only).
- Encrypted at rest: any field marked encrypted in the spec, via AWS
  KMS-managed keys per record.
- `national_id_hash`: SHA-256(salt || SSN); raw never persisted.
- AWS Secrets Manager holds: i2c API credentials, webhook signing secrets,
  per-operator HMAC secrets, KMS key ARNs.

### 9.3 Data Subject Requests
- CCPA right-to-delete / right-to-know: implement in Phase 2.
- Crypto-shredding remains the v2 strategy (rotate the per-person KMS
  data-key into destroyed state; ledger entries persist with PII
  unrecoverable).

### 9.4 Hot-path observability (v1 must-haves)
- Per-decision tracing (decision_id surfaces in i2c webhook response and
  in `credit.limit_event`)
- Latency histograms per tier and per rule (Datadog or AWS-native)
- Feature-freshness check (any feature stale > SLA → page)
- Decision-distribution monitor (sudden shift in approve/decline rate →
  page)
- i2c webhook timeout rate dashboard (lagging indicator of latency
  problems)

---

## 10. v1 Build Plan — 90 Days

### Days 0–14: Foundations + i2c partnership
- Cross River + i2c contractual setup (Travis + RT principals own this)
- AWS account + VPC + RDS Postgres + DragonflyDB + **FalkorDB** + KMS +
  Secrets Manager (1 day with Terraform)
- Go service skeleton with health checks, structured logging, tracing
- Postgres schema for `identity.person`, `credit.facility`,
  `credit.rule_ref` *(thin pointer per ADR-014; the rule itself lives
  in FalkorDB)*, `credit.limit_event`, `credit.drawdown`,
  `platform.operator`, `platform.binding`, plus outbox tables
- FalkorDB workspace with the 11 `:Concept` ontology nodes + 5 `:Rule`
  nodes seeded from `ontology/concepts/*.yaml` and
  `ontology/rules/*.yaml` (per ADR-013 YAML-as-source)
- i2c sandbox credentials + webhook endpoint stubs

### Days 15–35: Credit engine + decisioning hot path
- i2c auth-decisioning webhook handler with HMAC verification
- Tier 1 hard-limits implementation (5 checks)
- **Tier 2 evaluator**: rule-compilation pipeline (FalkorDB `:Rule`
  graph → compiled bytecode → DragonflyDB cache); per-request
  evaluation reads from cache, never traverses FalkorDB live
- 5 v1 rules loaded as `:Rule` nodes with full READS/MUTATES/CARRIES/
  GOVERNED_BY edges
- Feature store projection worker (the 7 v1 features)
- i2c `transaction.posted` webhook handler → feature store update +
  drawdown row
- **Latency spike** (in parallel with build): benchmark compiled-cache
  hot-path P99 against a representative rule set; resolves
  `oq-falkordb-rule-latency` open question
- Audit-trail explainability traversal endpoint
  (`GET /audit/limit-event/{id}/explain` — Cypher walks the graph)
- End-to-end test against i2c sandbox

### Days 36–55: Person master + operator binding + admin UI
- KYC event consumer from i2c (verified / expired / failed)
- Person creation flow + facility origination (manual underwriter approves
  initial limit)
- Operator onboarding (single operator for v1 — pick the most ready buyer)
- `platform.binding` create / revoke flow
- Self-exclusion endpoint (one button, kills the card via i2c API + sets
  Tier 1 flag)
- Underwriter admin UI (React or HTMX — single page, three views: pending
  applications, active facilities, underwriter queue)

### Days 56–75: Audit, observability, regulator-readiness
- Audit query API (every credit.limit_event for a person_id, with
  reason_code aggregation)
- Per-person export (CCPA-precursor)
- Datadog dashboards: latency, decision distribution, feature freshness,
  i2c webhook health
- Runbook for: i2c webhook outage, DragonflyDB outage, Postgres failover,
  underwriter escalation, regulator inquiry response

### Days 76–90: Pilot + first transactions
- One pilot operator live in NJDGE
- ~50 invited users, manually underwritten facilities
- Underwriter on call for every borderline decision
- Daily decision-distribution review with RT principals
- Tighten rules based on real traffic
- Go / no-go on broader rollout

---

## 11. Remaining Open Decisions

All ten of v0.1's open decisions have been closed (defaults accepted —
see workspace `responsible-technology` decision log). Only commercial
decisions remain, and these are not architectural:

- Cross River BIN-sponsor commercial terms (revenue share, settlement
  reserves, chargeback liability) — Travis + RT principals
- i2c contract specifics (decisioning-webhook SLA in writing, sandbox
  access, BIN-attached programs) — Travis + RT principals
- First pilot operator choice (which of the ready buyers — depends on
  jurisdictional fit and integration appetite) — Brook
- Underwriter staffing for v1 pilot (in-house vs contracted) — RT
  principals

---

## 12. What This Document Is Not

- It is not the formal spec — that's the eight-domain spec from RT
  Capital Partners. This is the architectural framing around it.
- It is not a Phase-2+ roadmap. Agent layer, multi-jurisdiction policy,
  offline feature store, schema registry, broker, microservices — all of
  that is real future work but explicitly **not** part of v1.
- It is not a sales document. Tradeoffs and what-we-deferred are surfaced.

---

## Appendix A — Glossary

- **Anchor**: mutable row representing current state (e.g.,
  `credit.facility.current_limit`). Derived from history; not source of
  truth.
- **History**: append-only event log (e.g., `credit.limit_event`). The
  source of truth.
- **Feature**: a derived signal computed from anchors and i2c webhook
  history, consumed by rules on the hot path.
- **Tier 1 / 2 / 3**: hard limits / declarative rules / LLM-agent
  underwriting. v1 ships Tier 1 and Tier 2 only.
- **Drawdown**: a credit consumption event triggered by an operator
  authorization on the i2c-issued card.
- **i2c**: Issuer-processor (i2cinc.com). The platform substrate VM
  is built on. Same stack pattern as Sightline Payments in US gaming.
- **Cross River**: Default BIN sponsor (Cross River Bank). Sightline
  precedent.
- **NJDGE**: New Jersey Division of Gaming Enforcement. Recommended v1
  launch jurisdiction.
- **Crypto-shredding**: Phase-2 GDPR/CCPA-compatible erasure technique;
  destroys per-record KMS data-key, ciphertext becomes unrecoverable
  without mutating the audit log.
