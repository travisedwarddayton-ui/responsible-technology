# Decision Log — Virtual Marker™ / RT Capital Partners

**Project:** Responsible Technology / RT Capital Partners — Virtual Marker™
**Patent:** US 12,573,261 B2 (Mar 10, 2026) — Negussie & Ianuzzi
**Source of truth:** FalkorDB workspace `responsible-technology` (`:Decision` nodes)
**This document:** human-readable ADR log rendered from the workspace

---

## How to use this log (read this first)

This is the single place to come when you need to ask: **why did we decide
X?** It is the durable memory of the project. Every architecturally
load-bearing call lives here, in the order it was made, with the
alternatives we considered and why we ruled them out.

**When you read it:**
- Each ADR is self-contained — read just one cold and you should understand
  what was decided and why.
- Decisions later in the list often **refine** earlier ones (e.g., ADR-006
  refines ADR-002). Refinements add detail without invalidating; if a
  decision is ever invalidated, it is marked `Superseded by ADR-NNN`.
- The "Settled Choices" appendix at the end captures the smaller technology
  picks (databases, frameworks, regions) that were resolved as defaults
  rather than full ADRs.

**When you make a new decision:**
1. Record it in the workspace via `mcp__workbench-memory__record_decision`
   (or the direct-Python fallback into the `workbench` container).
2. Regenerate this file from the workspace — the workspace is authoritative,
   this markdown is the rendered view.
3. The regeneration command lives at `/tmp/dump_decisions.py` (intent: move
   into `scripts/regen_decisions.py` once the project repo is set up).

**When you challenge a decision:**
- Find the ADR. Read the "Alternatives considered" and "Why this and not
  others" sections. The strongest challenges target the *reasoning*, not the
  conclusion. If the reasoning was wrong, record a superseding ADR.
- Don't silently change the architecture without an ADR. The whole point of
  this log is that future-you (or future-anyone) can audit how we got here.

**Cross-references:**
- `architecture.md` (v0.2) — RT-specific i2c+Postgres deployment
- `agent-flow.md` (v0.1) — LangGraph Tier-3 agent design
- `ontology-driven-architecture.md` (v0.1) — portable ontology layer (the
  productisation thesis)

---

## Quick reference

| #     | Date           | Decision                                                                                          | Tags                                |
|-------|----------------|---------------------------------------------------------------------------------------------------|-------------------------------------|
| ADR-001 | 2026-04-27 15:47 | Agentic-first data architecture; reject commodity EDW                                          | strategy · positioning              |
| ADR-002 | 2026-04-27 15:53 | Agentic posture sits ON TOP of the spec's OLTP spine (refines ADR-001)                          | architecture · refinement           |
| ADR-003 | 2026-04-27 16:07 | Frame architecture as a regulator control loop, not as the spec's eight-domain noun list         | architecture · framing              |
| ADR-004 | 2026-04-27 16:07 | Feature store is the architectural keystone — must close the spec's gap before Phase 1           | architecture · keystone · spec-gap  |
| ADR-005 | 2026-04-27 16:07 | Three-tier decision function (hard limits / rules / agent), all writing the same audit schema    | decision-function · audit-trail     |
| ADR-006 | 2026-04-27 16:29 | i2c is the platform substrate; VM is "decisioning brain on top of i2c" (refines ADR-002)         | platform · i2c · scope-boundary     |
| ADR-007 | 2026-04-27 16:37 | Single i2c card per person — one portable credential across all bound operators                  | i2c · card-model · portability      |
| ADR-008 | 2026-04-27 16:39 | Ship-fast posture: optimise for time-to-first-transaction with one US operator (~90-day v1)      | posture · phasing · scope-cut       |
| ADR-009 | 2026-04-27 16:51 | Use LangGraph for the Tier-3 agent layer; Postgres checkpointer = audit trail                    | agent-layer · langgraph             |
| ADR-010 | 2026-04-27 16:54 | **STRATEGIC PIVOT:** Portable ontology-driven decisioning overlay; FalkorDB holds the ontology   | strategy · ontology · platform-play |
| ADR-011 | 2026-04-27 17:03 | VoyageAI embeddings for ontology layer (voyage-3-large + voyage-code-3); dual-embedding pattern  | embedding · vendor                  |
| ADR-012 | 2026-04-27 17:09 | **Empirical confirmation:** voyage-finance-2 tested and rejected; stay with voyage-3-large       | embedding · empirical               |
| ADR-015 | 2026-05-13 17:35 | Decision endpoints become LangGraphs compiled from the FalkorDB :Rule subgraph; trust over latency | architecture · langgraph · trust-contract · refinement (ADR-009) |
| ADR-016 | 2026-05-13 20:30 | Three resolutions from the requirements-trace pass: Python (not Go); `DECLINE_WITH_REASON` (not `AUTHORISE_WITH_REASON`); explain endpoint at `/v1/decisions/{event_id}/explain` canonical + `/v1/audit/limit-event/{id}/explain` GET alias | engagement · language · api-contract · doc-alignment |
| ADR-017 | 2026-05-13 22:10 | One Postgres database per person (`vm_person_<uuid>`); shared catalogues stay in `vm_platform`; right-to-delete = `DROP DATABASE`; concept layer declares `scope: person \| platform` | data-model · purpose-binding · data-minimisation · privacy |
| ADR-018 | 2026-05-15 18:00 | The patent's core mechanism is captured as ONE regulatory-governor LangGraph with many entry/exit doors, not four sibling phase graphs. Strangler migration: governor stands alongside existing handlers, each phase migrates to route through it in its own commit. | architecture · langgraph · patent-core · strangler-migration |

---

## ADR-001 — Agentic-first data architecture; reject commodity EDW

**Workspace ID:** `a9bfbe1e-1920-4caf-953d-76c5c5a695ce`
**Date:** 2026-04-27 15:47 UTC
**Status:** Active · refined by ADR-002, ADR-006, ADR-010
**Tags:** architecture, positioning, agentic, engagement-strategy

### Context
First architectural framing for the engagement, made before the RT spec was
in hand. The question was: what shape should we propose?

### Decision
Pursue an **agentic-first data architecture** for Responsible Technology /
SWATS, **explicitly rejecting** a standard EDW (Snowflake/dbt) build.

### Reasoning
A standard EDW (ingest → dim/fact → BI semantic layer → dashboards) is a
commodity deliverable in 2026 — competitively undifferentiated and a
one-and-done engagement that ejects Travis the moment the warehouse stands
up. An agentic architecture (LLM agents over a graph + ledger + MCP-tooled
data plane, with the SWATS credit-governance domain encoded as queryable
structure) is differentiated, defensible, and inherently iterative — every
new agent / tool / metric is a new conversation, which keeps Travis in the
loop as the architect across the lifetime of the system.

### Alternatives considered
- **(a) Standard Snowflake/dbt EDW** — rejected: commodity, low margin,
  engagement ends at handoff.
- **(b) Lakehouse (Databricks/Iceberg)** — rejected: same shape, slightly
  fancier substrate, same engagement-ending dynamic.
- **(c) Agentic data plane** — chosen: graph-of-the-business + agents
  acting via MCP tools, with the credit-limit/risk-flagging domain modelled
  as first-class graph entities.

### Consequences
Strategic positioning of the engagement is set. We do not propose EDW.
Mitigation for the regulator-comfort risk (compliance teams may want a
"normal warehouse"): keep an auditable, SQL-queryable ledger underneath the
agents so "show me the warehouse" has an answer.

---

## ADR-002 — Agentic posture sits ON TOP of the spec's OLTP spine

**Workspace ID:** `735a2c8f-f7f4-4df0-8c77-32a931e827eb`
**Date:** 2026-04-27 15:53 UTC
**Status:** Active · refines ADR-001 · further refined by ADR-006
**Tags:** architecture, agentic, refinement, spec-aware

### Context
Recalibration after reading the RT Capital Partners "Virtual Marker™ Data
Architecture Specification". The spec prescribes an event-driven,
identity-anchored OLTP architecture with append-only audit trails (ledger,
limit_event), a declarative jsonb rules DSL, and 8 bounded domains. ADR-001
was made spec-blind; the spec is **NOT** an EDW — it is event-sourced OLTP,
which is a defensible substrate for a regulated product.

### Decision
The agentic posture sits **on top of** the spec's event-sourced OLTP spine.
It does **not** replace the relational schema or the event bus.

### Reasoning
The spec's substrate is correct for a regulated credit/gambling product and
we should not fight it. The agentic differentiation lives one level up:
1. **MCP tools** that wrap each domain's API for LLM agents to query/act
2. **Curated graph projection** of the 8 domains for semantic recall over
   the OLTP world
3. **Agent set** (Onboarding-Underwriter, Limit-Tuning, Risk-Triage,
   Compliance-Audit, Operator-Onboarding) operating against MCP tools and
   graph, with every action emitting back to `credit.limit_event` with
   `trigger_source = 'llm_agent'` (regulatory audit-trail compatible).

### Alternatives considered
- **(a) Argue against the spec's relational shape**, push graph-of-business
  as primary — rejected: politically risky, fights the client's pre-existing
  thinking, and the spec is well-formed.
- **(b) Drop the agentic angle**, execute the spec straight — rejected:
  kills the differentiation thesis from ADR-001.
- **(c) Accept the OLTP+event-bus spine; add agents on top** — chosen.

### Consequences
ADR-001's strategic positioning still holds. This ADR operationalises it
against the actual spec. Spec-defined components (event bus, jsonb rules,
8 domains) are accepted as substrate. Agent layer + graph projection + MCP
tools are the value-add layer above.

---

## ADR-003 — Frame architecture as a regulator control loop

**Workspace ID:** `f9d8fb23-291a-45ff-916e-27bb3c095a1a`
**Date:** 2026-04-27 16:07 UTC
**Status:** Active
**Tags:** architecture, framing, control-loop

### Context
Travis's distillation of the problem ("a database system that regulates
betting amount based on risk/spend features") is a verb — an active control
function. The spec's eight-domain framing is correct as a data-organisation
map but presents the architecture as a passive data store.

### Decision
Frame Virtual Marker's architecture as a **regulator control loop**
(sensors → decision → actuator + recorder), not as the spec's eight-domain
noun list.

### Reasoning
- Surfaces the **missing centre of the spec** (the feature store — see
  ADR-004).
- Presents the architecture as an **active regulator** rather than a passive
  warehouse.
- Surfaces the cross-cutting properties doing the load-bearing work:
  append-only-as-truth, `person_id`-as-universal-key.
- Each spec domain maps cleanly onto a role in the loop (anchor / sensor /
  decision / actuator / recorder / policy).

### Alternatives considered
- **Spec's top-down framing (8 domains)** — rejected: hides the
  feature-store gap behind a TOC; understates the active control flow.

### Consequences
`architecture.md` v0.2 is structured around the control loop. Client-facing
explanations lead with the loop, not the domain list.

---

## ADR-004 — Feature store is the architectural keystone

**Workspace ID:** `a99878f9-3d6c-42ca-8d58-7e92c0de4695`
**Date:** 2026-04-27 16:07 UTC
**Status:** Active
**Tags:** architecture, feature-store, keystone, spec-gap

### Context
The RT spec's `credit.rule.condition_json` evaluates "against feature
store" but never specifies what the feature store is. Without it, the rules
engine has nothing to read and the agent layer has nothing to reason over.

### Decision
The feature store is the **architectural keystone**. It must be specified
and stood up before Phase 1 of the build, even though the RT spec does not
specify it.

### Reasoning
Two-tier shape:
- **Online store** for hot-path point reads at P99 < 10ms (rules engine on
  every drawdown attempt).
- **Offline store** (Parquet on S3) for backtesting / regulator inquiries /
  agent training.

Feature definitions live in a single declared, versioned catalogue so a
regulator asking "what is feature X" gets one canonical answer.

### Alternatives considered
- **(a) Defer feature store to Phase 2; hard-code initial features into the
  rules engine** — rejected: the spec explicitly designs the rules engine
  around a feature store; removing it changes the contract.
- **(b) Make feature store Phase 1; pick technology** — chosen.

### Consequences
Phase 1 must include:
- Online feature store technology pick (resolved in ADR-008 / settled
  choices: DragonflyDB).
- ~10 hand-picked features (kyc_tier, affordability_score,
  total_stakes_24h, etc.) — enough to run Tier 1 + Tier 2 logic on one
  operator.

---

## ADR-005 — Three-tier decision function with shared audit schema

**Workspace ID:** `aca15632-e632-48d4-8ff8-d04f82bab3ce`
**Date:** 2026-04-27 16:07 UTC
**Status:** Active
**Tags:** architecture, decision-function, agentic, audit-trail

### Context
ADR-002 said agents go on top of the rules engine. This ADR pins down
*how*, at the concrete decisioning point.

### Decision
The decision function has **three tiers**, evaluated in order:
- **Tier 1 — Hard limits** (deterministic, ~1ms): KYC status, self-
  exclusion, sanctions/PEP, jurisdictional cap, hard freeze. Pure functions
  of anchor state. No feature-store reads. Short-circuit.
- **Tier 2 — Declarative rules** (jsonb DSL, ~10ms): the spec's
  `credit.rule` evaluated against the feature store. Priority-ordered,
  feature-flagged.
- **Tier 3 — LLM agent** (edge cases): manual limit-increase requests,
  borderline patterns where a free-text rationale matters more than a
  reason_code.

**Non-negotiable:** all three tiers (and the manual underwriter) write to
the **same** `credit.limit_event` schema with a populated `trigger_source`.

### Reasoning
Hard limits exist because some decisions must be unconditional safety. Rules
exist because they handle the high-volume hot path. Agents exist because
some decisions need narrative justification. The *shared audit schema* is
what makes agents regulator-friendly — without it, agents are a compliance
liability; with it, they are just another `trigger_source`.

### Alternatives considered
- Separate audit table per tier — rejected: regulator gets different
  shapes of answer depending on who decided. Not defensible.
- Agent decisions written through a "wrapper" that translates to
  `limit_event` — rejected: same data with extra indirection.

### Consequences
- Schema addition: `trigger_source` enum extended with `'llm_agent'` and
  later `'risk_triage_agent'` (ADR-009).
- Threshold for human sign-off on agent decisions deferred to Phase 2;
  tentative value: any limit change > 25% of `origination_limit`.
- A regulator asking "why was this person's limit decreased on May 14"
  gets the same shape of answer regardless of who/what decided.

---

## ADR-006 — i2c is the platform substrate; VM is "decisioning brain on top of i2c"

**Workspace ID:** `af5abdad-8cba-46c4-8af3-70196f16f250`
**Date:** 2026-04-27 16:29 UTC
**Status:** Active · refines ADR-002 and ADR-005 with concrete substrate
**Tags:** architecture, platform-substrate, i2c, scope-boundary

### Context
Brook (co-inventor / RT principal) confirmed that Virtual Marker is built
on **i2c Inc.** as the issuer-processor. **Sightline Payments** uses the
same stack (i2c processor + Cross River BIN sponsor) for US gaming, which
establishes regulatory and operational precedent.

### Decision
Virtual Marker is a **"decisioning brain on top of i2c"**, not a
greenfield wallet build.
- **i2c** is books-of-record for card issuance, authorization processing,
  the card transaction ledger, KYC orchestration, the fraud engine,
  settlement, and PCI scope.
- **Virtual Marker** is books-of-record for the credit facility state,
  decision rationale, the responsible-gambling rules engine, the feature
  store, and the agent layer.

The cleanest articulation to a regulator:
**i2c logs WHAT happened; Virtual Marker logs WHY.**

### Reasoning
- i2c already does payment-substrate concerns well. Duplicating creates
  reconciliation nightmares.
- We still need our own audit trail because regulators ask "why did you let
  this person bet $500 on Tuesday" — i2c can't answer that; only we can,
  because it was *our* rule that fired.
- Sightline + Cross River + i2c is a known-good stack in regulated US
  gaming. We follow the path.

### Alternatives considered
- **(a) Build a parallel wallet/ledger; treat i2c as just a card issuer** —
  rejected: duplicates i2c's books, creates reconciliation issues with the
  regulator, ignores why Brook chose i2c (PCI scope avoidance,
  time-to-market).
- **(b) Treat i2c as opaque; have minimal VM state** — rejected: we still
  need our own state for facility, rules, features, agent decisions, and
  the audit log of *why*.
- **(c) i2c-on-top-of: i2c books for payment substrate; VM books for
  decisioning** — chosen.

### Consequences
- Wallet & Ledger spec section becomes "i2c-owned with VM projection
  mirror for analytics" — VM does not maintain its own double-entry
  ledger.
- Hot path: operator → i2c auth network → i2c calls VM `/decision`
  webhook → VM responds approve/decline + amount → i2c authorizes → i2c
  posts to its ledger → i2c webhooks `transaction.posted` → VM updates
  feature store and projections.
- Default BIN sponsor: **Cross River** (Sightline pattern) — see settled
  choices.
- VM stays out of PCI DSS scope.

---

## ADR-007 — Single i2c card per person

**Workspace ID:** `1ab99aa9-c1c7-4685-b93e-f292d20ce820`
**Date:** 2026-04-27 16:37 UTC
**Status:** Active
**Tags:** i2c, card-model, portability, closed-question

### Context
Open question raised by ADR-006: does each person get one i2c card
accepted at all bound operators, or one card per person-per-operator?

### Decision
**Single i2c card per person.** One portable credential, accepted across
all bound operators.

Confirmed by Brook (via Travis 2026-04-27).

### Reasoning
This is the cleanest expression of the patent-claimed portability — one
credential, one credit facility, one universal `person_id`, accepted on
every operator the person is bound to. Operators are merchants in the
i2c/network sense; portability is achieved natively by the card being on
the network.

### Consequences (architectural simplifications)
- `credit.facility` is **1:1 with person**, regardless of operator.
- `platform.binding` collapses: no longer about credential mapping, only
  about **which operators are AUTHORISED** to charge this person + the
  operator-side customer-id for analytics.
- **Cross-operator concentration features come for free** (Herfindahl
  across operators, drawdowns_per_operator) — every charge flows through
  the same i2c BIN, so the cross-operator view is unified by construction.
- Authorization decisioning hook fires once per attempted charge,
  regardless of operator, against the same facility — uniform latency
  budget.
- **Self-exclusion is automatically system-wide** — kill the card, kill
  access to every operator simultaneously. No coordination problem.

---

## ADR-008 — Ship-fast posture: 90-day v1 with one US operator

**Workspace ID:** `08f19feb-f71d-464a-8445-4c378daf0996`
**Date:** 2026-04-27 16:39 UTC
**Status:** Active
**Tags:** posture, ship-fast, phasing, scope-cut

### Context
Travis (2026-04-27): "early-stage with buyers ready, US-based … this is
early stage with buyers ready. just need this up and going." The pressure
is time-to-market, not architectural perfection.

### Decision
Optimise the architecture for **time-to-first-transaction with one US
operator**, not for the eventual eight-domain regulated platform.
v1 target: **~90 days**.

Defer the agent layer, offline feature store, multi-jurisdiction policy
bundles, schema registry, message broker, and regulator-direct APIs to
Phase 2+.

### Reasoning
Lined-up operators and a patent's commercial thesis are waiting on revenue.
Architectural elegance that doesn't contribute to the first transaction is
deferred. The v1 must be **regulator-defensible** (audit log, append-only
`credit.limit_event`, KYC on file, hard-limit short-circuits) but does not
need to be **architecturally complete**.

### What stays in v1 (non-negotiable)
- Person master, `credit.facility`, `credit.limit_event` (append-only)
- `credit.rule` (small library, jsonb DSL — even 5 rules is enough)
- `credit.drawdown`, online feature store with ~7 features
- Tier-1 hard limits, Tier-2 declarative rules
- i2c webhook integration, KYC consumption from i2c
- One operator binding, USD only
- Audit log queryable by `person_id`

### What is cut from v1 (deferred to Phase 2+)
- Kafka/Redpanda — Postgres outbox + LISTEN/NOTIFY is enough for one
  service
- Agent layer (Tier 3) — manual underwriter handles edge cases
- Offline feature store — defer until backtesting is needed
- Schema registry — JSON in outbox is fine until a broker arrives
- Multi-jurisdiction policy bundles — pick **one state** (NJDGE) for v1
- Regulator-direct API — internal exports satisfy Phase 1 inquiries
- Microservice splits (modular monolith only)
- Full DSR / right-to-delete (CCPA precursor only)

### Consequences
- `architecture.md` v0.2 is structured around the 90-day plan in §10.
- All ten of the v0.1 "open architectural decisions" are closed at
  defaults (see Settled Choices).
- Only **commercial decisions** remain blocking: Cross River + i2c
  contracts, first pilot operator choice, underwriter staffing.

---

## ADR-009 — Use LangGraph for the Tier-3 agent layer

**Workspace ID:** `fc98ef9d-5569-45b0-bf51-80f36e2f6248`
**Date:** 2026-04-27 16:51 UTC
**Status:** Active · Phase 2 (deferred per ADR-008)
**Tags:** architecture, agent-layer, langgraph, tier-3, phase-2

### Context
ADR-005 introduced Tier-3 (LLM agent for edge cases). When Phase 2 ships
the agent layer, what framework?

### Decision
Use **LangGraph**: typed `StateGraph`, conditional edges, parallel
evaluator nodes, native human-in-the-loop interrupts, **Postgres-backed
checkpointer**. The checkpointer doubles as the agent-reasoning audit
trail.

### Reasoning
The Tier-3 work is multi-step, stateful, branching, tool-using,
human-in-the-loop, and auditable — exactly LangGraph's shape. The Postgres
checkpointer is the **killer feature**: every state mutation at every node
is persisted automatically, giving us a regulator-friendly audit trail of
agent reasoning **for free**, indexed by `agent_run_id` from
`credit.limit_event`.

### Alternatives considered
- **(a) Raw LLM with tool calls (ReAct loop)** — rejected: contract gets
  buried in prompt strings; a regulator can't be shown a clean diagram of
  what happened.
- **(b) Anthropic Managed Agents** — rejected for v2 because of Travis's
  local-only LLM preference (memory file `feedback_local_only.md`); revisit
  if local Qwen3.6 underperforms.
- **(c) Custom DAG framework** — rejected: LangGraph already solves
  checkpointing and interrupts.

### Consequences
- Schema additions: `trigger_source` enum gets `'llm_agent'` and
  `'risk_triage_agent'`; new `agent.run` table indexes LangGraph
  `thread_id`s to `credit.limit_event` rows for O(1) regulator lookups.
- Six agents share one pattern (canonical = Limit-Tuning Agent):
  Limit-Tuning, Risk-Triage, Onboarding-Underwriter, Compliance-Audit,
  DSR, Operator-Onboarding. See `agent-flow.md`.
- **Phase 2a starts only after Phase 1 has produced ~100 manually-
  underwritten decisions** to anchor the agent's quality bar. Shipping
  agents without ground truth is the standard agentic-failure mode.

---

## ADR-010 — STRATEGIC PIVOT: Portable ontology-driven decisioning overlay

**Workspace ID:** `1d7c733f-09de-434c-b739-5eee952df680`
**Date:** 2026-04-27 16:54 UTC
**Status:** Active · refines (does not supersede) ADR-001, ADR-002,
ADR-005, ADR-006, ADR-009 — all still apply, this changes the *frame*
**Tags:** architecture, strategic-pivot, ontology, falkordb, portability,
platform-play

### Context
Travis (2026-04-27): *"FalkorDB should hold the ontology for the agents.
This way the system plugs into any database system or EDW and it indexes
and discovers their database layer."*

This is a strategic-level reframe, not a tactical adjustment. It comes
after ADR-006 fixed RT's deployment to i2c+Postgres.

### Decision
Virtual Marker is a **portable ontology-driven decisioning overlay**:
- **FalkorDB** holds the canonical ontology (`Person`, `CreditFacility`,
  `LimitEvent`, `Drawdown`, `Rule`, `Feature`, `Operator`, `Binding`,
  `RiskSignal`, `ComplianceCase`, `Jurisdiction`) as a labeled property
  graph with embeddings.
- **Agents reason against the ontology**, not against tables.
- **Substrate adapters** discover and map any underlying database (OLTP,
  EDW, lakehouse) onto the ontology.
- **RT's i2c+Postgres is one instantiation** of the ontology, not the
  architecture.

### Reasoning
- TAM expands from "operators that adopt the i2c credential" to "any
  regulated organisation that needs RG / credit decisioning over data they
  already have".
- Finally lands ADR-001's "agentic-first NOT commodity EDW" positioning
  with full force — VM does not fight EDWs; it sits on top of whatever the
  customer has and adds the regulator-defensible decisioning layer they
  cannot build themselves.
- Generalises the same pattern Travis already built for Workbench memory
  (FalkorDB + Jina + Qwen3.6 + DuckDB ledger) from "Claude memory" to
  "enterprise regulated-decisioning brain".

### What changes (from prior ADRs)
1. **Agent tool surface (ADR-009):** no longer typed Postgres calls; becomes
   typed ontology calls. Adapter layer translates.
2. **New foundational component:** substrate discoverer + mapper. Reads
   `information_schema`, semantically matches discovered tables/columns to
   ontology concepts, surfaces proposals to a human, stores confirmed
   mappings as properties on `:Concept` nodes.
3. **New deliverable category:** per-substrate adapters. Phase 1 ships only
   `PostgresAdapter` (RT's deployment). Future adapters ship as new
   customers land.

### What does NOT change
- ADR-006 i2c integration — RT's specific deployment still runs on i2c;
  the ontology has an `Operator` concept that maps to the i2c merchant
  model in RT's case but could map differently for a customer not using
  i2c.
- ADR-005 three-tier decision function — still applies; tiers run against
  ontology-projected feature values.
- ADR-008 ship-fast posture — still applies, but Phase 1 scope re-examined.
  **Recommendation: ship RT vertical first with the ontology layer in
  place from day 1**, so the second customer's adapter is incremental work.

### Risks & mitigations
- **Scope creep** — "plugs into any database" is the kind of promise that
  consumes 18 months. *Mitigation:* ship ONE adapter (Postgres) in v1 with
  the ontology+adapter pattern proven; add adapters per-customer-deal.
- **Performance** — dispatching every agent tool call through an adapter is
  slower than direct SQL. *Mitigation:* feature store cache on hot path;
  agent calls are not on the auth-decisioning hot path.
- **Mapping quality** — semantic matching of customer schemas will produce
  wrong guesses. *Mitigation:* human-in-the-loop confirmation is mandatory;
  do NOT auto-apply mappings.

### Consequences
- `ontology-driven-architecture.md` v0.1 is the canonical for the platform
  layer.
- `architecture.md` v0.2 is now the *RT-specific instantiation detail* and
  needs a v0.3 redraft to fully integrate the ontology layer (already
  flagged at the top of v0.2).
- Workspace gets 11 `:Concept` nodes (the ontology) plus typed edges plus
  agent `REASONS_AGAINST → :Concept` and module `IMPLEMENTS → :Concept`
  wiring.

---

## ADR-011 — VoyageAI embeddings for ontology layer (dual-embedding pattern)

**Workspace ID:** `861b3f7e-639c-4478-a9c8-6c08ee9da3d1`
**Date:** 2026-04-27 17:03 UTC
**Status:** Active · empirically confirmed by ADR-012
**Tags:** embedding, voyage, ontology, vendor-choice

### Context
ADR-010 made FalkorDB the ontology layer. The ontology and discovery flow
both depend on embedding quality. What model?

### Decision
**VoyageAI** is the production embedding provider for the Virtual Marker
ontology layer:
- **`voyage-3-large` (1024-d)** for stored ontology concept embeddings
- **`voyage-code-3`** for substrate discovery-flow schema matching (subject
  to ADR-012's note that this should be empirically tested before Phase 2
  ships)
- **Jina Code v2 (768-d)** retained as the workspace-wide recall column on
  every `:Concept` node — **dual-embedding pattern**

### Reasoning (and the local-only tension)
Considered the recorded local-only LLM preference
(`feedback_local_only.md`). Concluded the local-only rationale (price,
security, predictability) was about **LLM inference**, not embeddings.
Embeddings are dramatically cheaper than LLM calls, are stored once with no
recurring API dependency on the hot path, and the security concern (data
leaving the perimeter) applies only to the discovery flow (customer schema
metadata), which is mitigated by the `local_embedder=true` config flag.

### Why dual-embedding?
The existing `:Concept` nodes already had `embedding` (Jina 768-d) for
workspace-wide `server.recall()` compatibility. Adding `voyage_embedding`
(1024-d) for VM-production ontology recall preserves both:
- Cross-workspace semantic recall (Jina 768) — `server.recall()` works
- VM-production ontology recall (Voyage 1024) — better quality on hot path

### Implementation notes
- API key sourced from existing `/home/darthship/code/cao-agent-platform/.env`
  (triple-replicated, primary). **TODO:** provision a dedicated
  `responsible-technology` VoyageAI key for billing/rate-limit isolation.
- `local_embedder=true` config flag swaps to a self-hosted embedder for
  security-sensitive customers.

### Consequences
- 11 `:Concept` nodes get a second `voyage_embedding` property.
- Production code uses custom Cypher with `vec.cosineDistance()` over
  `voyage_embedding` for ontology recall.
- Eventually (Phase 2+) the production system can drop the Jina embedding
  from `:Concept` nodes if cross-workspace recall is no longer needed.

---

## ADR-012 — Empirical confirmation: voyage-finance-2 rejected

**Workspace ID:** `59a70541-df2b-4d76-84a4-36223f5485f9`
**Date:** 2026-04-27 17:09 UTC
**Status:** Active · confirms ADR-011
**Tags:** embedding, voyage, ontology, empirical, rejected-alternative

### Context
Travis (2026-04-27): *"given the financial matter, choose the right
embedding model."* The intuitive answer was `voyage-finance-2` —
VoyageAI's domain-specialised model trained on financial documents. Tested
empirically before committing.

### Decision
**Confirmed `voyage-3-large` as the production ontology embedding model**
after empirical head-to-head comparison with `voyage-finance-2`.
`voyage-finance-2` underperforms severely on responsible-gambling /
personal-line-of-credit semantic queries despite its "finance" naming.

### Empirical evidence
Re-embedded all 11 `:Concept` nodes with `voyage-finance-2` and ran 7
representative smoke-test queries side-by-side against `voyage-3-large`.

| Query | finance-2 result | voyage-3-large result |
|---|---|---|
| changes to a credit limit over time | Binding (d=**0.96**) ✗ | **LimitEvent (0.31)** ✓ |
| universal identity of a verified bettor | Person ✓ | Person ✓ |
| rules that decide whether to authorise a wager | ComplianceCase (**0.98**) ✗ | RiskSignal (0.52) (~Rule) |
| where a wager is placed | LimitEvent (**0.95**) ✗ | **Drawdown (0.51)** ✓ |
| regulator-defensible audit trail of credit decisioning | Binding (**1.01**) ✗ | **LimitEvent (0.44)** ✓ |
| compulsive gambling patterns | RiskSignal ✓ | RiskSignal ✓ |
| facility utilisation and outstanding balance | CreditFacility ✓ | CreditFacility ✓ |

`voyage-finance-2` returned cosine distances near 1.0 (essentially "no
semantic match") on **4 of 7 queries** that `voyage-3-large` answered
correctly with distances 0.3-0.5.

### Reasoning
Likely explanation: `voyage-finance-2`'s training corpus skews to
**corporate-finance** documents (10-Ks, earnings calls, equity research,
bond ratings). Our domain is **BNPL / consumer-line-of-credit /
responsible-gambling regulation** — much closer to what general-purpose
models see in their consumer-finance and gambling-news training mix than
to what a traditional-finance specialist sees. **Domain specialisation
can hurt when the specialty doesn't overlap the actual use case.**

### Methodological lesson (the durable takeaway)
> **Do not trust domain-name match. Run head-to-head smoke tests with
> representative queries before committing to a model.**

This took ~5 minutes and saved us from shipping a worse model. The same
applies to `voyage-code-3` for discovery: should be empirically tested
against a representative set of customer schema columns vs `voyage-3-large`
before the discovery flow ships in Phase 2.

### Regulator-facing benefit
"We chose embedding model X after empirical comparison with the
alternatives, with these specific tests" is a much stronger answer than
"we picked finance-2 because it had finance in the name."

### Consequences
- `voyage_embedding` on all 11 `:Concept` nodes restored to
  `voyage-3-large` vectors.
- `voyage-finance-2` recorded as a **tested-and-rejected** alternative —
  do not revisit without new evidence.
- Open question added to `ontology-driven-architecture.md` §10: empirically
  test `voyage-code-3` vs `voyage-3-large` for schema matching before
  Phase 2 discovery flow ships.

---

# Settled Choices Appendix

These are smaller technology and tactical choices that were resolved at
defaults during the ship-fast scoping (ADR-008). Not full ADRs because
none of them required head-to-head deliberation, but recorded here so
future-you knows what was picked and where.

All resolved 2026-04-27.

| ID | Choice | Resolution | Resolver |
|---|---|---|---|
| oq-i2c-card-model | i2c card model | one i2c card per person | Brook (via Travis) — see ADR-007 |
| oq-i2c-bin-sponsor | BIN sponsor | Cross River (Sightline pattern) | Travis (ship-fast default) |
| oq-i2c-fraud-overlap | Fraud-engine overlap | Both run in parallel: i2c=fraud, VM=responsible-gambling. Either can decline. | Travis |
| oq-i2c-webhook-sla | Decisioning webhook P99 SLA | Target P99 ≤ 200ms VM-side; confirm with i2c during integration | Travis |
| oq-i2c-merchant-model | Operators as merchants | Each operator a separate MID (chargeback isolation + per-operator analytics) | Travis |
| oq-i2c-kyc-flow | KYC ownership | i2c orchestrates KYC providers; VM consumes verified events as identity master | Travis |
| oq-i2c-settlement | Settlement & chargeback model | Cross River default unless commercial terms dictate | Travis |
| oq-event-bus | Event bus technology | **Phase 1: Postgres outbox + LISTEN/NOTIFY** (no broker). Phase 2: Redpanda | Travis |
| oq-feature-online | Online feature store | DragonflyDB (Redis-compatible, predictable tail latency) | Travis |
| oq-feature-offline | Offline feature store | Parquet on S3 + DuckDB for ad-hoc | Travis |
| oq-vault | Secret/PII vault | AWS KMS + AWS Secrets Manager | Travis |
| oq-language | Application language | **Go** (regulated-fintech default; large hiring pool) | Travis |
| oq-hosting | Hosting | **AWS us-east-1** (US gaming familiarity; Cross River + i2c patterns) | Travis |
| oq-oltp | OLTP database | Postgres (managed: RDS/Aurora). Citus only if/when sharding required | Travis |
| oq-schema-registry | Schema registry | Phase 1: not needed. Phase 2: Apicurio when broker introduced | Travis |
| oq-agent-runtime | Agent runtime/model | Local Qwen3.6 for prototyping; production model TBD when agent layer ships | Travis |
| oq-service-boundary | Service boundary at MVP | Modular monolith (single Go service); peel `credit-engine` only if latency demands | Travis |

---

# Lessons Learned

Durable methodological lessons accumulated during this engagement.
Re-read these before making the equivalent decision on the next project.

### L1 — Don't trust domain-name match without empirical testing
*(from ADR-012)* `voyage-finance-2` had "finance" in the name and is a
real, well-trained model — but its training corpus (corporate finance) did
not overlap our domain (consumer credit + gambling regulation). A 5-minute
head-to-head test saved us from shipping a worse model. Apply this
discipline to any vendor-named-with-domain-affinity choice.

### L2 — Read the spec before proposing the architecture
*(from ADR-002)* ADR-001 was made spec-blind and proposed an EDW-rejection
posture against a strawman EDW. The actual spec was event-sourced OLTP — a
defensible substrate that did not need rejection. Always read what already
exists before proposing the alternative.

### L3 — Frame architecture as the active verb, not the passive nouns
*(from ADR-003)* Travis's distillation ("system that regulates betting
based on risk/spend features") sharpened a 8-domain spec into a control
loop. The verb framing surfaced the missing centre (feature store) that
the noun framing had obscured. Always ask: what is the active question
this system has to answer?

### L4 — Agents are regulator-friendly only via shared audit schema
*(from ADR-005, ADR-009)* The Tier-3 LLM-agent layer is defensible to a
regulator only because every agent action ends up in `credit.limit_event`
with the **same shape** as a rules-engine action. Without the shared
schema, agents are a compliance liability. Apply this pattern to any
agent-meets-regulated-system design.

### L5 — Don't ship agents without ground-truth examples
*(from ADR-009)* Phase 2a (first agent) starts only after Phase 1 has
produced ~100 manually-underwritten decisions. Those become the few-shot
examples and the quality bar. Shipping agents without ground truth is the
standard agentic-failure mode.

### L6 — Local-only is about LLM inference, not embeddings
*(from ADR-011)* The recorded local-only preference
(`feedback_local_only.md`) was about price/security/predictability of LLM
inference. Embeddings are a different cost profile (cents/year vs
dollars/hour), have different security mitigations, and can be cloud-vendor
without violating the spirit of the preference. Don't apply preferences
mechanically across distinct cost surfaces.

### L7 — Refine, don't supersede, until proven wrong
*(throughout)* Most ADRs in this log refine prior ones rather than
supersede them. ADR-001's strategic positioning still holds; ADR-002,
ADR-006, and ADR-010 all add detail without invalidating. Reserve
`Superseded by` for cases where the prior reasoning is *wrong*, not where
it is *incomplete*.

---

# How to Add a New Decision

1. **Make the call.** Identify alternatives, weigh them, pick one.
2. **Record to FalkorDB workspace** via the MCP tool or direct-Python
   fallback:
   ```python
   server.record_decision(
       summary="<one-sentence conclusion>",
       rationale="<why this and not alternatives>",
       workspace="responsible-technology",
       tags=["..."],
       thoughts="<full reasoning chain + alternatives considered>",
       thoughts_summary="<2-3 sentence digest>",
       supersedes=None,  # or prior decision UUID if invalidating
   )
   ```
3. **Regenerate this file** by re-running the dump + render pipeline.
4. **Update the cross-references** in `architecture.md`,
   `agent-flow.md`, or `ontology-driven-architecture.md` if the new
   decision touches those.
5. **If the new decision invalidates a prior one**, set `supersedes` to
   the prior decision's UUID and update the prior ADR's status here to
   `Superseded by ADR-NNN`.

---

## ADR-015 — Decision endpoints become LangGraphs compiled from the FalkorDB :Rule subgraph; trust is the optimisation target

**Workspace ID:** `pending-sync`
**Date:** 2026-05-13 17:35 UTC
**Status:** Active · refines ADR-009 (which scoped LangGraph to Tier-3 only)
**Tags:** architecture, decision-runtime, langgraph, trust-contract, replay, audit, refinement

### Context
ADR-009 chose LangGraph for the **Tier-3 agent layer** — the borderline-case escalation path — and explicitly deferred it to Phase 2. The Tier-1/Tier-2 hot path was kept as a flat Python evaluator (`vm/evaluator/engine.py`) running over `load_rules()`.

Travis (2026-05-13): *"Latency is something you can buy with faster hardware. I need maximised trust that this will apply the correct rules."*

That value function — trust over latency, asymmetric stakes (wrong rule applied = regulatory event; slow rule applied = a bet finishes 80ms later) — promotes LangGraph from "Tier-3 escalation only" to **the universal decision-time runtime**, and turns the FalkorDB rule graph from descriptive metadata into the program that the runtime walks.

### Decision
Every endpoint that participates in a credit-governance **decision** is implemented as a LangGraph state machine compiled from the FalkorDB `:Rule` subgraph. The compiled artifact runs in three modes — LIVE (commit + audit + checkpoint), SIMULATE (skip writes, return shadow Decision), REPLAY (load checkpoint, render trace) — over the same node set.

Pure introspection endpoints (`GET /v1/rules/{id}`, `GET /v1/personas`, etc.) stay as plain handlers; the LangGraph pattern is reserved for judgement endpoints.

### The 8-clause trust contract
This ADR is binding only if each clause is enforced by CI, not by promise. The clauses:

1. **Every `:Rule` is its own LangGraph node.** No "tier_n_evaluate" super-node. The rule's `:Rule.id` is the LangGraph node id. The audit log records *"R-PR-011 evaluated against features {…}, fired with reason FACILITY_SUSPEND_ACH_VELOCITY"* — node-by-node.
2. **Rule-graph edges drive LangGraph topology at compile time.** `READS` → upstream gather node. `MUTATES` → downstream writer node. `CARRIES` → reason-code auto-attached. `GOVERNED_BY` → jurisdiction-gated branch. `CITES` → compile-time provenance assertion (no rule compiles without an authority).
3. **Checkpointer writes to Postgres in the same transaction as `audit.event_log`.** One source of truth. No "decision with no audit" or "audit with no replayable state."
4. **No LLM nodes in any Tier-1/Tier-2 decision graph.** LLM nodes live in Tier-3 escalation graphs only, with strict determinism: `temperature=0, seeded, recorded {model_id, version, prompt, response}`, byte-identical replay enforced.
5. **Versioned compiled artifacts.** Every decision records `rule_versions_hash` + `compiled_artifact_id`. Replay loads the *original* artifact, not the current one. Rule changes do not invalidate yesterday's decisions.
6. **Compile-time validators are gates, not warnings.** Every `:Rule` must have ≥1 `CITES` edge; every `condition_dsl` must parse; every `MUTATES` target must have a downstream writer; every `CARRIES` reason_code must exist; `EFFECT_ORDER` must be total over observed effects; every `READS` feature must have a registered projector.
7. **Differential testing during migration.** The legacy `vm/evaluator/engine.py` and the new LangGraph runtime run in parallel on every decision call. Disagreements are recorded in `audit.explain_divergence` (for explain) or an equivalent ledger (for live). Legacy retires only after the agreed shadow window with zero divergence.
8. **The contract is testable.** For each clause above there is a CI test that fails red on regression. Trust-first means red builds, not promises.

### Reasoning
- The SWATS positioning (ADR-001, ADR-010) is *agentic-first, not commodity EDW*. Compiling the rule graph into the runtime program makes the rules first-class operationally — they're not just data the evaluator reads, they *are* the program.
- ECOA "explain this decision" stops being a custom code path. With a Postgres checkpointer, the explanation **is** the saved state of the original run. `POST /v1/decisions/{id}/explain` = load checkpoint → render transitions. The audit trail and the explanation are one artifact, not two.
- Simulation, replay, and live decisioning collapse into one implementation. Three endpoints, one runtime, one trust substrate.
- The latency cost (estimated 50–150ms vs the current ~5ms) is the price of structural auditability, and is what Travis explicitly bought.

### Alternatives considered
- **(a) Keep the flat evaluator; bolt on a parallel audit layer.** Rejected: the audit layer would not be structurally tied to the decision; replay would always be "best-effort narration" of a stored decision, not byte-identical re-execution. ECOA defensibility wants the latter.
- **(b) LangGraph for explain only; flat evaluator for live.** Rejected: two implementations of the conflict-resolution sort, two test suites, drift risk forever.
- **(c) Custom DAG framework instead of LangGraph.** Rejected for the same reasons as ADR-009: LangGraph's PostgresSaver checkpointer is the killer feature; reimplementing it is months of work for no gain.

### Consequences
- Schema additions (commit 1, this PR): `credit.limit_event.rule_versions_hash`, `credit.limit_event.compiled_artifact_id`, `audit.explain_divergence` ledger table, `vm_meta.migrations_applied` ledger.
- New module: `src/vm/decisions/` for compiled-artifact builders.
- New module: `src/vm/service/routers/` — the wallet routes migrate out of `api.py` for readability as part of the broader refactor.
- The Tier-3 limit-tuner scaffold in `src/vm/agent/graph.py` becomes the second consumer of the same checkpointer infrastructure (not the first).
- **First build:** `POST /v1/decisions/{event_id}/explain` (replay mode), differential-tested against `vm.chat.tools.explain_decision`. Lowest-stakes failure mode; proves the trust contract before the `/authorise` migration.
- The legacy `vm.chat.tools.explain_decision` Python implementation stays in place until `audit.explain_divergence` has been empty for the agreed shadow window (number TBD by Travis; suggested target: 10⁶ decisions + 30 days).

### Cross-references
- Refines ADR-009 (LangGraph for Tier-3 → LangGraph for *every* decision endpoint).
- Anchors on ADR-001 (agentic-first), ADR-005 (three-tier decision function), ADR-010 (portable ontology overlay).
- See also: `docs/agent-flow.md` for the Tier-3 LangGraph scaffold this ADR extends, `docs/rules-engine-architecture.md` §1 (FalkorDB/Postgres/Dragonfly boundary), the trust contract memory at `~/.claude/projects/-home-darthship/memory/project_rt_trust_first_langgraph.md`.

---

## ADR-016 — Three resolutions from the requirements-trace pass (language · response wording · explain path)

**Workspace ID:** `pending-sync`
**Date:** 2026-05-13 20:30 UTC
**Status:** Active · resolves three open items surfaced during the 2026-05-13 requirements-trace pass against `swats_briefing.pdf` + `virtual_marker_engagement.pdf` + `docs/architecture.md` v0.2 + `docs/ontology-driven-architecture.md` v0.1
**Tags:** engagement, language, api-contract, doc-alignment, traceability

### Context
The 2026-05-13 requirements-trace pass (HiveMind row `vm-traceability-matrix-2026-05-13`) surfaced three discrepancies between the existing codebase and the authoritative docs. Each needed an answer before more code shipped.

### Decision

**1 · Implementation language: Python.**
The codebase is Python (FastAPI + psycopg + langgraph). `architecture.md` v0.2 §8 said "v1 = a single Go service". Travis confirmed (2026-05-13) the production target is Python. `architecture.md` is bumped to v0.3 with a §8 amendment.

**2 · Decision response wording: spec wins.**
VM brief §3 pins the decision response contract to `AUTHORISE | DECLINE | DECLINE_WITH_REASON`. The codebase shipped `AUTHORISE_WITH_REASON` on the soft-signal branch. Updated `src/vm/service/api.py` + `src/vm/chat/tools.py:simulate_authorise` to emit `DECLINE_WITH_REASON`. CI test in `tests/test_adr_016_resolutions.py` asserts no bare `AUTHORISE_WITH_REASON` literal remains in those modules.

  - Note on semantics: the soft-signal branch still *authorises* the underlying transaction (the bet clears). The string `DECLINE_WITH_REASON` is the spec's chosen wording for "there is a reason the operator must surface" — it does not necessarily mean the bet was declined. The `soft_effect` field on the response continues to distinguish soft-signal authorise from hard decline.

**3 · Explain endpoint path: canonical + alias.**
- Canonical: `POST /v1/decisions/{event_id}/explain` (shipped in commit 2; consistent with the rest of the `/v1/` API surface; supports future request-body extensions like simulate-mode flags).
- Alias: `GET /v1/audit/limit-event/{event_id}/explain` (matches the regulator/operator-facing audit-query naming in `architecture.md` v0.2 §10, lifted under the `/v1/` prefix for API consistency).
- Single shared handler `_run_explain()` in `src/vm/service/routers/decisions.py`. Both URLs return identical state.
- `architecture.md` v0.3 amendment updates the §10 path to include the `/v1/` prefix.

### Reasoning
1. **Language**: re-implementing the existing Python codebase in Go is a large undertaking with no clear payoff for the v1 build. Python's LangGraph + FastAPI + psycopg stack is well-supported, latency is manageable inside i2c's auth window, and Phase-2 peeling-into-services remains available if profiling demands it.
2. **Response wording**: the spec is the partner contract. Letting the code drift from the spec means partners write integration code against the wrong string; that's a worse outcome than a tiny refactor today.
3. **Explain path**: keeping both paths preserves backward compatibility (commit 2 shipped `/v1/decisions/...`; commits 3-4 + the chat-tool rewire integrate against it) while satisfying the architecture doc's regulator-facing URL convention. One handler, two URLs is cheap; the trust contract holds once for both.

### Consequences
- `architecture.md` bumps from v0.2 → v0.3 with the three amendments captured in a header block.
- The CI gate (`make docker-test`) gains four new tests in `tests/test_adr_016_resolutions.py`. A regression to any of the three resolutions fails the build.
- Any partner integrations still expecting `AUTHORISE_WITH_REASON` need to be notified; we control both the spec and the code, so the wording is now consistent.
- The audit-shaped GET alias is the URL we promote to regulators/auditors for the ECOA explain story; the POST canonical is what tooling and the internal LangGraph use.

### Cross-references
- Surfaced during the 2026-05-13 requirements-trace pass (HiveMind: `vm-traceability-matrix-2026-05-13`).
- Updates: `docs/architecture.md` v0.2 → v0.3 (§8 language; §10 explain path).
- Anchors on: VM engagement brief §3 (decision response contract), §4.2 (API surface), §5.4 (Right to Explanation), and `docs/architecture.md` §10 (audit-trail explainability endpoint).

---

## ADR-017 — One Postgres database per person; shared catalogues in `vm_platform`; concept-level scope partitioning

**Workspace ID:** `pending-sync`
**Date:** 2026-05-13 22:10 UTC
**Status:** Active · partitions ADR-006 (i2c substrate) and ADR-014 (FalkorDB ontology) along a privacy axis; sets the routing contract for the PersonRouter (future commit) and for the per-person migration runner.
**Tags:** data-model, purpose-binding, data-minimisation, privacy, partitioning, right-to-be-forgotten

### Context
Up through commit 6 the codebase assumed a single shared Postgres database (`vm_app`) with row-level security keyed by `person_id` for separation. RLS works, but it has three properties that conflict with the engagement's stated privacy posture (VM brief §6.2 Purpose Binding, §6.6 Data Minimisation; architecture §9.3 Crypto-shredding / Right-to-be-forgotten):

1. **Right-to-delete is a logical delete, not a physical one.** Erasing a person under RLS requires either soft-delete columns (forensically unsatisfying) or a coordinated multi-table `DELETE`+`VACUUM FULL` that races against any in-flight query. Under one-DB-per-person the right-to-delete primitive is `DROP DATABASE vm_person_<uuid>` — a single, atomic, kernel-level operation that leaves no fragments.
2. **Purpose binding is enforced topologically, not contractually.** With a per-person DB, a query that would have to JOIN across two persons CAN'T — there is no shared connection it can run on. RLS depends on every query author remembering to set `app.person_id`; the per-person DB removes that footgun entirely.
3. **Blast radius of a credential leak is one person, not the population.** A leaked vm_app password under RLS exposes the whole substrate; a leaked vm_person_<uuid> password exposes that person only.

Travis explicitly confirmed (2026-05-13 via AskUserQuestion) the literal interpretation: one Postgres database per person, not "one schema per person inside a shared DB". The trade-offs (write-amplification on shared catalogues, more connections, per-person migration fan-out) are accepted because the privacy primitive is the dominant requirement.

### Decision

**1 · Two database classes.**
- `vm_person_<uuid>` — one Postgres database per Person. Holds all of that person's identity/wallet/credit/activity/rg/audit rows. Connection string is resolved at request time from `person_id`. Right-to-delete = `DROP DATABASE` (single SQL statement, atomic, terminal).
- `vm_platform` — one shared database for the four catalogues that are NOT per-person: the Rule library, Feature catalogue, Operator registry, Jurisdiction registry. These are read-mostly, evolve by deploy, and have no person association — duplicating them per person would inflate the migration matrix from O(M) to O(N · M) and break atomic rule updates.

**2 · The :Concept layer declares scope.**
Every `:Concept` node in FalkorDB now carries a `scope` property of either `"person"` or `"platform"`. Captured at the YAML source (`ontology/concepts/*.yaml`) and persisted by `scripts/seed_concepts.py` (commit 7). The 11 canonical concepts partition as:
- **Person-scoped (7):** `Person`, `CreditFacility`, `LimitEvent`, `Drawdown`, `Binding`, `RiskSignal`, `ComplianceCase`. All map `rt-i2c-postgres.database = "vm_person_${person_id}"`.
- **Platform-scoped (4):** `Rule`, `Feature`, `Operator`, `Jurisdiction`. All map `rt-i2c-postgres.database = "vm_platform"`.

The split is asserted in CI (`tests/test_ontology_concepts.py::test_person_scoped_concepts_match_adr017` and `…_platform_scoped_…` plus `…_mappings_database_field_matches_scope`). A new concept must declare a scope or `scripts.seed_concepts._load_concept_yaml` raises `ValueError` — fail-closed.

**3 · Routing is a single lookup at request entry.**
A future `PersonRouter` (commit 7 runtime, separate from this spec commit) reads the `:Concept`'s `scope` + `mappings.rt-i2c-postgres.database` template to resolve the connection per request. For person-scoped reads/writes, the router substitutes `${person_id}` into the template; for platform-scoped, it uses `vm_platform` directly. The router is the ONLY place that holds the dictionary `person_id → connection_string`.

**4 · Migrations fan out per-person.**
The existing `scripts/migrations/apply.py` is repointed against `vm_platform` for catalogue migrations; a new per-person migration runner (commit 7 runtime) iterates the live person set and applies the same SQL to each `vm_person_<uuid>`. The sha256-immutability check still holds — a migration's hash is recorded once per database in that database's own `vm_meta.migrations_applied` row, so partial fan-outs are resumable.

### Reasoning
Two privacy properties matter for this engagement: regulators can audit a person's full chain on demand (Right to Explanation, VM §5.4 / arch §10), and persons can request total erasure (Right-to-be-forgotten, VM §6.6 / arch §9.3). One DB per person makes both primitives near-trivial: the explain query has a single connection scope, and the erasure primitive is a single SQL statement. RLS could approximate this but only by convention — and "convention" is exactly the failure mode that produced the cross-table data leaks the spec is trying to prevent.

The platform catalogues are intentionally NOT duplicated. They are the spec's "shared truth" — every person is decisioned against the same rule library; that's how regulators tell us we applied policy consistently across persons. Duplicating Rules into N person-DBs makes the consistency claim unverifiable and slows rule deploys to O(N).

The :Concept layer was already the agent-side schema oracle (ADR-014); making it the routing oracle as well unifies "what is a CreditFacility" with "where does CreditFacility data live". The seeder fails-closed on missing scope, so the next person who adds a concept in YAML cannot accidentally land in either substrate-layout assumption silently.

### Consequences
- `ontology/concepts/*.yaml` × 11 — each now declares `scope:` and a `database:` field under `mappings.rt-i2c-postgres`. Source-of-truth lives here (ADR-013).
- `scripts/seed_concepts.py` — validates scope at parse time; persists `c.scope` to FalkorDB during MERGE.
- `tests/test_ontology_concepts.py` — four new tests assert scope presence, the 7/4 split, and the database routing pattern. Drift fails CI.
- `docs/architecture.md` v0.3 → v0.4 amendment header captures the routing contract; §9 (data model) gets a per-person-DB sub-section in the next full re-issue.
- **Future runtime work (NOT in this commit):** PersonRouter (request-time connection resolver), per-person migration runner, connection pool with `LRU(persons)` eviction, person-provisioning workflow (`CREATE DATABASE vm_person_<uuid>` + apply migrations). All deferred to a runtime commit; this commit is spec-only.
- **Cost-shape change:** the substrate grows from one Postgres DB to N+1 (one per person + `vm_platform`). On i2c-managed Postgres this is a config + capacity question, not an architectural risk. Connection-pool sizing becomes a function of active-person concurrency, not total person count.

### Cross-references
- Anchors on: VM engagement brief §6.2 (Purpose Binding), §6.6 (Data Minimisation); `docs/architecture.md` §9.3 (Crypto-shredding / Right-to-be-forgotten); `docs/ontology-driven-architecture.md` §3 (the 11 :Concept nodes).
- Refines: ADR-006 (i2c is the platform substrate) by specifying how the OLTP spine is partitioned; ADR-014 (FalkorDB ontology) by adding the `scope` property to :Concept.
- Updates: `docs/architecture.md` v0.3 → v0.4 (data-model amendment header).
- HiveMind: persisted as `vm-adr-017-per-person-db` in workspace `responsible-technology`.

---

## ADR-018 — Regulatory governor: the patent's core captured as ONE LangGraph

**Workspace ID:** `pending-sync`
**Date:** 2026-05-15 18:00 UTC
**Status:** Active · partially implemented (strangler in progress — C15 ships the skeleton)
**Tags:** architecture, langgraph, patent-core, strangler-migration, governor

### Context

By commit 14 we had four operational LangGraph / handler surfaces:
  - Phase B `/webhooks/i2c/decision` — a compiled LangGraph (`vm.decisions.decide`)
  - Phase C `/webhooks/i2c/transaction-posted` — a procedural handler
  - `POST /v1/decisions/simulate` — invokes the Phase-B LangGraph in dry-run
  - REPLAY explain — its own LangGraph

This decomposition mirrored the deployment topology (one webhook per phase) rather than the patent's claim topology. The patent's actual invention is one regulatory function with many invocation points — **"regulate the spending of a player based on conditions held in the database"** (Travis, 2026-05-15).

Four sibling graphs duplicate effort and let the trust contract drift per-phase. The right shape is one graph whose nodes ARE the patent's claim elements, with entry adapters that map each trigger payload into the same state shape.

### Decision

**1 · One regulatory-governor LangGraph.** `vm.governor` is the single compiled graph. Its 14 nodes are organised in three regions:

  - **Loaders** (6 nodes): `load_person`, `load_facility`, `load_rules`, `load_features`, `load_compliance`, `load_bindings`
  - **Regulators** (3 nodes): `regulate_tier1`, `regulate_tier2`, `resolve_outcome`
  - **Effects** (5 nodes): `compute_effects`, `render_disclosure`, `emit_audit_trail`, `commit_effects`, `propagate`

Plus `compute_artifact` to stamp the version pin between loaders and regulators.

**2 · Many entry/exit doors.** `vm.governor.entries.*` adapt each trigger (`decision`, `posted`, `simulate`, `reuw`, `operator`) into a `GovernorState` seed. `vm.governor.exits.*` project the final state into caller-specific responses. The core graph is identical across triggers.

**3 · Fresh re-implementation of the regulator sweep.** `vm.governor.nodes.regulators` does NOT delegate to `vm.evaluator`. The sweep, restrictiveness ordering, winner-resolution, and response-string mapping are independent implementations. The DSL evaluator (`vm.rules.dsl.eval_expr`) is shared because it's a pure language interpreter; nothing else is.

**4 · Differential ledger is meaningful from day one.** A frozen 13-case corpus (`test_governor_vs_evaluator_corpus.py`) gates every commit by asserting the governor's decision matches the legacy Evaluator's. The moment they disagree on any corpus row, CI fails red. This is the load-bearing property — and it works only because (3) above is honoured.

**5 · Strangler migration.** The governor stands NEXT TO existing handlers. Each phase migrates to route through the governor in its own follow-up commit, behind a `VM_GOVERNOR_HOT_PATH=on/off` env flag with a shadow-comparison window:

  - **C15 (this commit)**: governor skeleton + corpus gate.
  - **C16**: `/webhooks/i2c/decision` routes through the governor in shadow mode.
  - **C17**: `/webhooks/i2c/transaction-posted` routes through it.
  - **C18**: `/v1/decisions/simulate` routes through it.
  - **C19**: `propagate` (Phase D — cross-operator broadcast) lit up.
  - **C20+**: continuous re-underwriting (Phase C4) reuses the same core.

**6 · Compiled-artifact id covers everything.** `compute_compiled_artifact_id` folds (rule_versions_hash, feature_catalog_hash, governor_handler_version, schema_version) into one content-addressed key stamped on every `credit.limit_event`. Replay loads the exact compiled bundle.

### Reasoning

The four-graph decomposition was wrong because it mirrored the deployment topology rather than the patent's claim topology. The governor framing puts the patent's actual invention at the centre of the codebase rather than letting it be an emergent property of four separate flows.

Strangler over big-bang because the existing Phase B + C handlers are 195/229 of our test suite — a big-bang refactor would put a quarter of the test surface at risk for one commit. Strangler lets each phase migrate behind a feature flag with the divergence ledger as the safety net.

Fresh re-implementation over delegation because the divergence ledger only catches drift if the two sides are independent code paths. A delegating implementation produces zero divergence by construction — the ledger becomes wallpaper. Fresh code makes it a real regression catcher.

### Consequences

- `vm.governor` is a new top-level module (~800 lines across state, nodes, entries, exits, graph, artifact).
- 25 new tests gate the governor: 11 skeleton-shape / artifact / dry-run / replay tests + 13 differential-corpus rows + 1 size pin.
- `docs/patent-workflow-engineering.md` v1 (973 lines) documented the 4-phase decomposition; that doc gets a v2 once C16/17/18 have moved traffic onto the governor. Until then it's an accurate description of the implementation-side topology + the governor is the authoritative architecture.
- ADR-018 supersedes the four-graph implicit framing carried in earlier ADRs.
- **Future runtime work (NOT in this commit):** C16/17/18 wire each phase through the governor. C19 implements `propagate`. C20+ reuses the core for stream re-uw + audit-query agent.

### Cross-references

- Anchors on: US Pat 12,573,261 B2 (the invention); `docs/patent-workflow-engineering.md` (the implementation-side teardown); VM brief §3 (decision response contract).
- Refines: ADR-015 (LangGraph trust contract) by generalising the LIVE-graph pattern from one decision endpoint to one universal regulator; ADR-017 (per-person DB) by making PersonRouter scoping the only routing concern the governor's loaders care about.
- HiveMind: persisted as `vm-regulatory-governor-framing` (the framing decision) + `vm-commit-15-governor-skeleton` (this commit).
