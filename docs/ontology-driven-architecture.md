# Virtual Marker™ — Ontology-Driven Architecture

**Status:** Draft v0.1 · 2026-04-27 · **see ADR-014 update at end of §3** — rules now live in this graph too, alongside concepts.
**Companion:** `architecture.md` v0.2 (i2c+Postgres deployment) — note v0.3
needed to fully integrate this layer
**Companion:** `agent-flow.md` v0.1 — agent tool surface gets re-typed
against the ontology
**Companion:** `ontology-creation-process.md` v0.1 — the *how* (creation, evolution, per-customer mapping) to this doc's *what*.
**Diagrams:** `docs/diagrams/` — see especially `01-three-layer-stack`, `03-ontology-graph`, and `08-rules-in-graph` for this doc.

> **Update 2026-04-27 (ADR-014):** the FalkorDB graph now holds **both
> ontology concepts AND rules**. Rules are first-class graph entities
> (`:Rule` nodes with `READS`/`MUTATES`/`CARRIES`/`GOVERNED_BY` edges to
> `:Concept`/`:ReasonCode`/`:Jurisdiction`). The rules engine is a graph
> query engine; agents do GraphRAG over the unified rule+ontology
> graph; explainability is mechanical graph traversal. See
> `docs/diagrams/08-rules-in-graph` and `architecture.md` §6 Tier 2.

---

## 1. Strategic Framing

Virtual Marker™ is **not** a credit-decisioning system built on i2c and
Postgres. That description fits one specific deployment (RT Capital
Partners, US gaming, Phase-1 v1).

Virtual Marker™ **is** a **portable, ontology-driven decisioning overlay**
that:

- Holds a **canonical ontology** of regulated-credit / responsible-gambling
  concepts as a labeled property graph in **FalkorDB**, with embeddings
- Runs a small fleet of **LangGraph agents** that reason against the
  ontology — not against tables — to compute and audit credit-limit
  decisions
- Connects to any underlying **data substrate** (OLTP, EDW, lakehouse) via
  **substrate adapters** that discover the substrate's schema, semantically
  map it onto the ontology, and dispatch ontology queries as
  substrate-specific SQL/Cypher/Spark/etc.

**Implication for TAM:** the customer is no longer "operators that adopt
the i2c-issued credential". The customer is **any regulated organisation
that needs RG / credit / risk decisioning over data they already have** —
sportsbooks with their own data warehouse, casinos with a Snowflake-based
analytics stack, lottery operators on Databricks, fantasy operators on
plain Postgres, even non-gaming consumer-credit shops. The data layer
they already paid for becomes Virtual Marker's substrate; Virtual Marker
adds the regulator-defensible decisioning layer they cannot build
themselves.

**Implication for IP defensibility:** the ontology + the adapter pattern
+ the agent flows = the moat. The substrate is commodity. RT Capital
Partners' patent (US 12,573,261 B2) covers the credit-aggregation
mechanism; the ontology-driven overlay is the productised expression of
that mechanism that scales beyond a single deployment.

**Precedent / inspiration:** this is the same pattern that powers
Workbench memory in this very session — FalkorDB + Jina Code v2
embeddings + Qwen3.6 + DuckDB ledger — generalised from "Claude's memory"
to "enterprise regulated-decisioning brain". The substrate that proves
the pattern works locally on a single machine is the same substrate that
runs the production deployments.

---

## 2. Three-Layer Stack

```
┌──────────────────────────────────────────────────────────────────┐
│  LAYER 3 — AGENT FLOWS (LangGraph)                              │
│                                                                   │
│  Limit-Tuning · Risk-Triage · Onboarding-Underwriter ·           │
│  Compliance-Audit · DSR · Operator-Onboarding                    │
│                                                                   │
│  Reason against ONTOLOGY, not against tables.                    │
│  Tools: get_concept(name) → ontology node + projected values.    │
└─────────────────────────────────┬────────────────────────────────┘
                                  │ ontology queries
                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│  LAYER 2 — ONTOLOGY (FalkorDB)                                   │
│                                                                   │
│  :Concept nodes with embeddings:                                 │
│    Person · CreditFacility · LimitEvent · Drawdown · Rule ·      │
│    Feature · Operator · Binding · RiskSignal · ComplianceCase ·  │
│    Jurisdiction                                                  │
│                                                                   │
│  Each concept carries:                                           │
│    - canonical definition (for agent prompts + regulator docs)   │
│    - relationships to other concepts (typed edges)               │
│    - mapping property (per-substrate table/column locations)     │
│    - embedding (Jina Code v2, 768-dim)                           │
│                                                                   │
│  Cypher + semantic recall for agent context-gathering.           │
└─────────────────────────────────┬────────────────────────────────┘
                                  │ adapter dispatch
                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│  LAYER 1 — SUBSTRATE ADAPTERS                                    │
│                                                                   │
│  PostgresAdapter · SnowflakeAdapter · BigQueryAdapter ·          │
│  DatabricksAdapter · IcebergAdapter · …                          │
│                                                                   │
│  Each adapter:                                                   │
│    - DISCOVERS schema (information_schema → catalogue)           │
│    - SEMANTIC-MATCHES discovered tables/columns to ontology      │
│      concepts using embeddings                                   │
│    - SURFACES proposed mappings to a human for confirmation      │
│    - DISPATCHES ontology queries as substrate-specific SQL       │
│    - PROJECTS substrate rows back as ontology instances          │
└─────────────────────────────────┬────────────────────────────────┘
                                  │
                                  ▼
                    ╔══════════════════════════╗
                    ║  CUSTOMER'S DATABASE     ║
                    ║                          ║
                    ║  Postgres · Snowflake ·  ║
                    ║  BigQuery · Databricks · ║
                    ║  i2c-driven OLTP · …     ║
                    ╚══════════════════════════╝
```

The customer's database stays where it is. The customer keeps owning it.
Virtual Marker reads through the adapter, writes back through the adapter,
and never asks the customer to migrate data.

---

## 3. The Ontology

### 3.0 Embedding strategy (dual-embedding)

Every `:Concept` node carries **two embeddings**:

| Property | Model | Dim | Purpose |
|---|---|---|---|
| `embedding` | Jina Code v2 (Workbench-hosted) | 768 | Workspace-wide semantic recall (compatibility with the cross-workspace `server.recall()` and Jina-embedded `:Decision` / `:Module` nodes) |
| `voyage_embedding` | **VoyageAI `voyage-3-large`** (1024-d) | 1024 | VM-production ontology recall — the path agents and the discovery flow query through. **Chosen after empirical head-to-head against `voyage-finance-2`**, which underperformed on responsible-gambling / consumer-credit queries because its training corpus skews to corporate finance (SEC filings, equity research) — not our domain. Domain *name* match is not domain *content* match. |

This is a deliberate design choice, not a transition state. Reasons:
- **Workspace-wide recall** (e.g., "show me everything related to the affordability concept across the FalkorDB graph") requires uniform-dim embeddings on every node; that's the Jina 768-d column.
- **Production ontology recall** (e.g., "find the concept that semantically matches this customer column `KYC_LEVEL`") wants best-in-class quality. That's voyage-3-large at 1024-d.
- Both are populated at concept-write time and stored in FalkorDB; no recurring API cost on the recall path.

Production ontology queries use FalkorDB's `vec.cosineDistance()` over `voyage_embedding`:
```cypher
MATCH (c:Concept) WHERE c.workspace = $ws
RETURN c.name, vec.cosineDistance(c.voyage_embedding, vecf32($q)) AS dist
ORDER BY dist ASC LIMIT 5
```
where `$q` is the query embedded with voyage-3-large at runtime.

**Pluggable embedder for security-sensitive customers:** a config flag `local_embedder=true` swaps to a self-hosted embedder (Jina Code v2 in Workbench, or a dedicated voyage-3-large clone in the customer's VPC) for deals where embedding customer schema metadata cannot leave the customer perimeter. The dual-embedding pattern accommodates this — the local-embedder mode just skips the `voyage_embedding` column population and falls back to the `embedding` column for all recall.

### 3.1 Concepts and definitions

The ontology is small and stable. ~11 concepts cover the entire
regulated-credit / responsible-gambling decisioning surface.

| Concept            | Definition (regulator-facing) |
|--------------------|-------------------------------|
| `Person`           | The verified-identity subject of credit decisions. Stable across operators / merchants / sub-brands. |
| `CreditFacility`   | A line of credit extended to a Person, with current_limit, outstanding_balance, status, currency, jurisdiction. |
| `LimitEvent`       | An immutable record of a change to a CreditFacility's current_limit, with reason_code, trigger_source, actor_id, narrative. |
| `Drawdown`         | A consumption of available_credit, linked to a transaction at an Operator. |
| `Rule`             | A declarative policy that, when its condition over Features is true, mutates a CreditFacility (writing a LimitEvent). |
| `Feature`          | A derived signal computed from history, consumed by Rules and Agents. Has a definition, source events, freshness SLA, and value type. |
| `Operator`         | A regulated venue where Drawdowns may originate (sportsbook, casino, exchange, lottery, fantasy, poker). Carries jurisdiction. |
| `Binding`          | An authorisation linking a Person to an Operator: which operators may charge against this Person's facility. |
| `RiskSignal`       | A welfare / responsible-gambling signal raised against a Person (self-exclusion, affordability concern, harm pattern). |
| `ComplianceCase`   | A regulator inquiry, SAR/STR case, or DSR concerning a Person. |
| `Jurisdiction`     | A regulatory regime (NJDGE, NGCB, MGCB, UKGC, MGA, …) with policy bundle and reporting requirements. |

### 3.2 Relationships (typed edges)

```
(Person)-[:HOLDS]->(CreditFacility)
(CreditFacility)-[:CHANGED_BY]->(LimitEvent)
(CreditFacility)-[:DRAWN_VIA]->(Drawdown)
(Drawdown)-[:OCCURRED_AT]->(Operator)
(Drawdown)-[:CONSUMES]->(CreditFacility)
(Person)-[:AUTHORISED_AT]->(Binding)-[:FOR]->(Operator)
(Person)-[:UNDER_REGULATION_OF]->(Jurisdiction)
(CreditFacility)-[:GOVERNED_BY]->(Jurisdiction)
(Rule)-[:READS]->(Feature)
(Rule)-[:MUTATES]->(CreditFacility)
(LimitEvent)-[:TRIGGERED_BY]->(Rule)         // when trigger_source='rules_engine'
(LimitEvent)-[:DECIDED_BY]->(Person)         // when trigger_source='manual_underwriter' (the underwriter)
(LimitEvent)-[:DECIDED_BY]->(Agent)          // when trigger_source='llm_agent'
(RiskSignal)-[:RAISED_AGAINST]->(Person)
(ComplianceCase)-[:CONCERNS]->(Person)
(Feature)-[:DERIVED_FROM]->(Drawdown|LimitEvent|RiskSignal|...)
```

Edge types are also stable. New customer = new mappings; rarely new
edges.

### 3.3 Mapping property

Every `:Concept` node carries a `mappings` property: a JSON map from
substrate-id to substrate-specific location.

```json
{
  "rt-i2c-postgres": {
    "table": "identity.person",
    "primary_key_column": "person_id",
    "fields": {
      "Person.id":              "identity.person.person_id",
      "Person.legal_name":      ["identity.person.legal_first_name",
                                 "identity.person.legal_last_name"],
      "Person.kyc_tier":        "identity.person.kyc_tier",
      "Person.jurisdiction":    "identity.person.jurisdiction_code"
    }
  },
  "acme-snowflake-prod": {
    "table": "ANALYTICS.CUSTOMER.DIM_PLAYER",
    "primary_key_column": "PLAYER_UUID",
    "fields": {
      "Person.id":              "ANALYTICS.CUSTOMER.DIM_PLAYER.PLAYER_UUID",
      "Person.legal_name":      "ANALYTICS.CUSTOMER.DIM_PLAYER.FULL_NAME",
      "Person.kyc_tier":        "ANALYTICS.CUSTOMER.DIM_PLAYER.KYC_LEVEL",
      "Person.jurisdiction":    "ANALYTICS.CUSTOMER.DIM_PLAYER.STATE_CODE"
    }
  }
}
```

The mapping is the entire portability mechanism. Add a customer = add a
new key to every concept's `mappings` property. Remove a customer = strip
the key. The ontology itself does not change.

---

## 4. The Discovery + Mapping Flow

When a new customer (or a new substrate within a customer) comes online,
the system runs a one-time **discovery** flow that:

1. **Connects** to the substrate read-only with provided credentials
2. **Catalogues** all schemas, tables, columns, types, and foreign keys
   via the substrate's metadata API:
   - Postgres: `information_schema.tables` / `columns` / `key_column_usage`
   - Snowflake: `INFORMATION_SCHEMA.TABLES` / `COLUMNS`
   - BigQuery: `INFORMATION_SCHEMA.TABLES` + `INFORMATION_SCHEMA.COLUMNS`
   - Databricks / Iceberg: `DESCRIBE TABLE EXTENDED` + `SHOW TBLPROPERTIES`
3. **Embeds** each discovered table and column using **VoyageAI
   `voyage-code-3`** (best-in-class for SQL / table / column metadata)
   (`<schema>.<table>: <column> (<type>) — <inferred description from
   column comments + naming convention>`). For security-sensitive
   deployments, falls back to a self-hosted embedder via the
   `local_embedder=true` config flag.
4. **Semantic-matches** discovered embeddings against the ontology concept
   embeddings (cosine similarity, then Qwen3 reranker for precision —
   same pattern as Workbench memory recall)
5. **Proposes** a mapping for each concept:
   ```
   Person.id → ANALYTICS.CUSTOMER.DIM_PLAYER.PLAYER_UUID  (similarity 0.91)
   Person.legal_name → ANALYTICS.CUSTOMER.DIM_PLAYER.FULL_NAME  (0.87)
   Person.kyc_tier → ANALYTICS.CUSTOMER.DIM_PLAYER.KYC_LEVEL  (0.83)
   ⚠ Person.jurisdiction → 3 candidates:
       STATE_CODE (0.78), COUNTRY (0.71), JURIS_FLAG (0.64)
   ✗ ComplianceCase → no candidates above threshold (0.60)
   ```
6. **Surfaces** to a human (data architect at the customer or RT side) via
   an admin UI for confirmation, override, and gap-filling
7. **Stores** confirmed mappings as the substrate-id key in each concept's
   `mappings` property in FalkorDB
8. **Validates** by running a small test query through the adapter for
   each mapped concept (read 10 rows; ontology-project them; check types)

Concepts with no mappable substrate columns get explicit `null` mappings
— the system knows it can't compute them, and flags rules/agents that
depend on them.

---

## 5. The Adapter Layer

Each substrate has its own adapter. All adapters implement a common
interface:

```python
class SubstrateAdapter(Protocol):
    substrate_id: str
    substrate_kind: Literal["postgres", "snowflake", "bigquery", "databricks", "iceberg-trino", ...]

    def discover(self) -> SubstrateCatalogue: ...
        # Returns the raw schema catalogue for the discovery flow

    def project(self, concept: str, query: OntologyQuery) -> list[ConceptInstance]: ...
        # Reads through the mappings and returns ontology-shaped instances

    def write_event(self, concept: str, instance: ConceptInstance) -> str: ...
        # Writes back (e.g., a LimitEvent) through the mappings

    def stream_events(self, concept: str, since: datetime) -> Iterator[ConceptInstance]: ...
        # For feature-store population from append-only sources

    def health(self) -> dict: ...
```

**Phase 1 (RT vertical):** ship `PostgresAdapter` only. RT's deployment
is `substrate_id = "rt-i2c-postgres"`.

**Phase 2+ (per-customer-deal):** ship adapters as needed. Each new
adapter is incremental work — a few weeks of engineering plus the
discovery-flow tuning for that substrate's idioms.

**Hot-path optimisation:** the auth-decisioning webhook (i2c → VM, with
a sub-200ms budget) does NOT round-trip through the adapter for every
feature read. The feature store is the cache: feature values are
projected once via the adapter at write time, stored in DragonflyDB,
read directly from DragonflyDB on the hot path. The adapter is on the
write path, not the hot read path.

---

## 6. Agents Reason Against the Ontology

The agent tool surface from `agent-flow.md` §4 changes shape:

**Before (typed Postgres calls):**
```python
get_facility(person_id) -> Facility  # returns a Postgres row
```

**After (typed ontology calls):**
```python
get_concept(name="CreditFacility", filter={"holder.id": person_id}) -> ConceptInstance
# returns an ontology-shaped instance, projected by whichever adapter
# is configured for this deployment
```

The agent prompt describes Person, CreditFacility, etc., in terms of
their canonical ontology definitions (which are stored on the `:Concept`
nodes in FalkorDB and pulled into the system prompt at agent-graph
compile time). The agent never sees a table name, a column name, or a
substrate-specific quirk. That is by design: an agent that works on RT's
deployment works unchanged on a Snowflake-deployed customer because the
ontology surface is identical.

This is also what makes the agent flows **regulator-friendly across
deployments** — the same prompt, the same evaluator chain, the same
audit trail shape, regardless of substrate. A regulator inspecting two
different deployments sees identical reasoning structures.

### Tool-implementation pattern (per ontology call)
```
agent calls get_concept("CreditFacility", filter={...})
  → OntologyTool resolves CreditFacility :Concept node from FalkorDB
  → reads the active substrate's mapping from concept.mappings[substrate_id]
  → dispatches to SubstrateAdapter.project("CreditFacility", query)
  → adapter generates substrate-specific SQL using mappings
  → adapter executes against customer database
  → adapter projects rows back into ConceptInstance shape
  → OntologyTool returns ConceptInstance to agent
```

---

## 7. RT's Deployment as One Instantiation

RT Capital Partners' deployment is the v1 reference implementation:

| Concept            | Substrate id `rt-i2c-postgres` mapping                              |
|--------------------|---------------------------------------------------------------------|
| `Person`           | `identity.person`                                                   |
| `CreditFacility`   | `credit.facility`                                                   |
| `LimitEvent`       | `credit.limit_event` (append-only)                                  |
| `Drawdown`         | `credit.drawdown` (rows materialised from i2c `transaction.posted` webhooks) |
| `Rule`             | `credit.rule`                                                       |
| `Feature`          | DragonflyDB online + Postgres `feature.catalogue` definitions       |
| `Operator`         | `platform.operator` (each = one i2c merchant)                       |
| `Binding`          | `platform.binding`                                                  |
| `RiskSignal`       | `responsible.signal` (Phase 1 minimal: self-exclusion only)         |
| `ComplianceCase`   | `compliance.case` (Phase 2)                                         |
| `Jurisdiction`     | `reference.jurisdiction` (Phase 1: `{"NJDGE": {...}}`)              |

The `architecture.md` v0.2 doc describes exactly this deployment in
detail. Nothing in v0.2 is invalidated; what's added is **the layer
above** that makes the same design portable.

---

## 8. Sketch — Plugging Into a Hypothetical Snowflake Customer

A US sportsbook ("Acme Sports") has all their player + transaction +
KYC data in Snowflake (`ANALYTICS.PLAYER`, `ANALYTICS.WAGER`,
`COMPLIANCE.KYC_RECORD`, etc.). They want Virtual Marker's RG /
credit-decisioning, but they don't want to migrate any data.

**Onboarding flow:**

1. Acme provides a read-only Snowflake user + a write-allowed schema
   (`ANALYTICS.VIRTUAL_MARKER_WRITE`) for VM to write LimitEvents,
   Drawdowns, RiskSignals back into.
2. VM runs the discovery flow: catalogues ~50 tables, embeds them,
   semantic-matches against the 11 ontology concepts.
3. Acme's data architect confirms / corrects mappings via the admin UI.
   `Person → ANALYTICS.PLAYER`, `Drawdown → ANALYTICS.WAGER` (with a
   filter clause for credit-funded wagers), `KYC fields →
   COMPLIANCE.KYC_RECORD`. The few mismatches (no `affordability_score`
   column → use a derived feature; no `compliance_case` table → VM
   creates one in `VIRTUAL_MARKER_WRITE`) get explicit defaults.
4. VM writes the confirmed `acme-snowflake` mapping into FalkorDB.
5. The `SnowflakeAdapter` is wired up. Feature-store population runs as
   a Snowflake → DragonflyDB CDC pipeline (Snowflake change-data-capture
   stream, polled every N seconds).
6. VM's auth-decisioning webhook is wired into Acme's existing
   transaction-authorisation flow (whatever that looks like — Acme's
   sportsbook PSP, not necessarily i2c).
7. Same agents, same rules library, same audit trail discipline. Acme's
   regulator sees identical decision-reasoning shape as RT's.

**Engineering effort to onboard Acme** (assuming `SnowflakeAdapter`
already exists from a prior customer): ~2 weeks of mapping confirmation +
integration plumbing. Without an existing `SnowflakeAdapter`: ~6-8 weeks
to ship the adapter + onboard.

This is the productisation thesis. The first customer (RT) pays for
building the platform; every subsequent customer pays mostly-margin
because the platform already exists.

---

## 9. What Stays in v1 vs Phase 2+

The ship-fast 90-day v1 plan in `architecture.md` §10 is preserved with
**one addition**: the ontology layer in FalkorDB has to be in place from
day one, even though only one substrate adapter (Postgres for RT)
ships in v1.

**v1 ontology scope:**
- 11 `:Concept` nodes seeded in FalkorDB with definitions, relationships,
  embeddings
- `rt-i2c-postgres` mapping populated for all 11 concepts
- `OntologyTool` Python module that wraps FalkorDB lookups and dispatches
  through `PostgresAdapter`
- `PostgresAdapter` implementation
- Agents (when they ship in Phase 2) use `OntologyTool` from day one;
  no typed-Postgres-tools intermediate step

**Explicitly deferred:**
- Discovery flow (information_schema → embed → match → propose UI). RT's
  mapping is hand-curated in v1; discovery flow is Phase 2.
- Second adapter. First non-Postgres adapter ships when the first
  non-Postgres customer signs.
- Multi-tenancy of the FalkorDB ontology graph — v1 is single-tenant
  (one ontology graph). Phase 2 introduces tenant isolation when needed.

**Cost of doing this in v1 vs deferring it entirely:** ~1-2 extra weeks
of engineering in the 90-day plan to seed the ontology graph and write
the `OntologyTool` + `PostgresAdapter`. Cost of NOT doing it in v1: a
much harder Phase-2 retrofit, and agents shipping with substrate-specific
tools that have to be re-typed later.

---

## 10. Open Decisions

| # | Decision | Default |
|---|----------|---------|
| O1 | FalkorDB hosting for production | Same Workbench-style compose pattern, on AWS EC2 with EBS-backed volume; managed FalkorDB Cloud when GA |
| O2 | ~~Embedding model in production~~ **CLOSED** | **`voyage-3-large` (1024-d) for stored ontology embeddings; `voyage-code-3` for substrate discovery schema matching (pending its own empirical test before Phase 2 ships); Jina Code v2 (768-d) retained as workspace-wide recall column on every `:Concept` node (dual-embedding pattern). Pluggable `local_embedder=true` config flag for security-sensitive customers. Note: `voyage-finance-2` was empirically tested and rejected — performed worse than voyage-3-large on responsible-gambling/consumer-credit queries because its training corpus is corporate finance, not our domain.** |
| O3 | Tenant isolation model | Single graph in v1; per-tenant graph in Phase 2 (FalkorDB supports multi-graph) |
| O4 | Adapter SDK / interface stability | Pin Python `Protocol` in v1; promote to a published SDK at customer #3 |
| O5 | Discovery-flow UI ownership | Phase 2; build inside the existing underwriter admin UI as a new section |
| O6 | Confidence-threshold for auto-mapping | Defer; v1 is hand-curated only |

---

## 11. What This Document Is Not

- It is not a replacement for `architecture.md` v0.2. v0.2 describes RT's
  specific i2c+Postgres deployment in implementation detail; this doc
  describes the layer above that makes RT's deployment one of many.
- It is not a green light to add adapters speculatively. Ship the
  Postgres adapter for RT; add adapters when customers sign.
- It does not specify the LangGraph node code for ontology-aware tools
  in detail — that lives in `agent-flow.md` v0.2 (TBD).
- It does not commit RT to building a multi-customer product before v1
  ships for RT itself. RT's revenue is the funding mechanism for the
  platform thesis.
