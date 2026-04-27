# Virtual Marker™ — Ontology Creation Process

**Status:** Draft v0.1 · 2026-04-27
**Companion:** `ontology-driven-architecture.md` v0.1 (the *what*); this doc is the *how*.
**Authoritative ADRs:** ADR-010 (ontology-driven architecture), ADR-011 (VoyageAI embeddings), ADR-012 (empirical model selection), ADR-013 (YAML-as-source-of-truth — `a126cee8`).
**Diagrams:** `docs/diagrams/03-ontology-graph` (the current 11 concepts).

---

## 0. Two distinct processes (read this first)

The word "ontology creation" gets used loosely. There are actually **two
different lifecycles** that share the same FalkorDB store but have
different owners, cadences, and failure modes:

| Process | What it does | Who owns it | When it runs |
|---|---|---|---|
| **A — Domain Modeling** | Creates / refines / retires the canonical concepts (Person, CreditFacility, …) and their relationships. | Data architect + domain SME (Brook + RT principals) + me as facilitator. | Rarely — when the business / regulation introduces a new noun, or when an existing concept is found wanting. |
| **B — Substrate Discovery** | Maps the canonical concepts onto a *specific customer's* database. | The Substrate-Discovery Agent + the customer's data architect (human-confirmed). | Once per customer per substrate, at onboarding. Re-runs on substrate schema changes. |

Both write to FalkorDB. Both touch `:Concept` nodes. But the contracts
are different: Process A changes the ontology *itself* (impacts every
deployment); Process B changes only that customer's `mappings[]` property
on each concept.

If you're confused about a particular operation, ask: *"Does this change
what a Person IS, or only where this customer happens to store one?"*
First → Process A. Second → Process B.

---

## 1. Source of Truth: YAML in Version Control

Per ADR `a126cee8`, the **canonical ontology lives as YAML files in git**.
FalkorDB is a derived store — applied from YAML by CI on merge. If
FalkorDB is ever wiped, re-apply from YAML and re-embed.

### 1.1 Repository layout
```
ontology/
  concepts/                      # :Concept nodes (the ontology)
    person.yaml
    credit-facility.yaml
    limit-event.yaml
    drawdown.yaml
    rule.yaml                    # the CONCEPT of Rule (meta)
    feature.yaml
    operator.yaml
    binding.yaml
    risk-signal.yaml
    compliance-case.yaml
    jurisdiction.yaml
  rules/                         # :Rule nodes (the actual rule library)
    velocity-24h-cap.yaml        # ⚙ ADR-014 — rules are graph entities,
    utilisation-85-freeze.yaml   #   not jsonb in Postgres
    affordability-low-block.yaml
    concentration-single-operator.yaml
    kyc-expiring-soon.yaml
  reason-codes/                  # :ReasonCode nodes (adverse-action taxonomy)
    afford-breach.yaml
    velocity-spike.yaml
    utilisation-high.yaml
    concentration-high.yaml
    kyc-expiring-soon.yaml
  jurisdictions/                 # :Jurisdiction nodes (policy bundles)
    njdge.yaml                   # v1: one state
  fixtures/
    recall-smoke-tests.yaml      # the queries that gate CI (see §6)
    rule-explanation-fixtures.yaml  # representative LimitEvents +
                                 # expected explainability traversals
                                 # (regression check for ADR-014 path)
  mappings/
    rt-i2c-postgres.yaml         # (optional override file per substrate)
    acme-snowflake.yaml          # (future, per customer)
```

The same YAML-as-source-of-truth pattern (ADR-013) applies to all four
node types — concepts, rules, reason codes, jurisdictions. CI parses
each, embeds with VoyageAI, applies to FalkorDB. The `:Rule` nodes
specifically also trigger compiled-cache regeneration in DragonflyDB so
the hot path stays fast (per ADR-014 §6 of architecture.md).

### 1.2 Concept YAML schema
```yaml
# ontology/concepts/credit-facility.yaml
id: concept-credit-facility
name: CreditFacility
schema_version: 1
status: active                    # active | deprecated | retired
deprecated_in_favor_of: null
definition: >
  A line of credit extended to a Person, with current_limit,
  outstanding_balance, status, currency, jurisdiction.
description: >
  The regulated quantity. Every decision and every rule and every agent
  ultimately mutates this. One Person typically has one active
  CreditFacility; multiple over time as facilities open and close.
  current_limit is mutable in real-time and is the primary value the
  auth-decisioning hook reads.
fields:
  - { name: id,                   type: UUID,                 required: true }
  - { name: holder,               type: ref(Person),          required: true }
  - { name: status,               type: enum(pending|active|suspended|frozen|closed) }
  - { name: currency,             type: char(3) }
  - { name: origination_limit,    type: decimal(18,4) }
  - { name: current_limit,        type: decimal(18,4),        mutable: true }
  - { name: available_credit,     type: decimal(18,4),        derived: true }
  - { name: outstanding_balance,  type: decimal(18,4),        derived: true }
  - { name: utilisation_pct,      type: decimal(5,2),         derived: true }
  - { name: apr,                  type: decimal(5,2) }
  - { name: affordability_score,  type: int(0-100) }
relationships:
  - { kind: out, type: CHANGED_BY,    target: LimitEvent }
  - { kind: out, type: DRAWN_VIA,     target: Drawdown }
  - { kind: out, type: GOVERNED_BY,   target: Jurisdiction }
  - { kind: in,  type: HOLDS,         source: Person }
  - { kind: in,  type: MUTATES,       source: Rule }
  - { kind: in,  type: CONSUMES,      source: Drawdown }
mappings:
  rt-i2c-postgres:
    table: credit.facility
    primary_key_column: facility_id
    fields:
      CreditFacility.id:                  credit.facility.facility_id
      CreditFacility.holder:              credit.facility.person_id
      CreditFacility.status:              credit.facility.status
      CreditFacility.currency:            credit.facility.currency
      CreditFacility.origination_limit:   credit.facility.origination_limit
      CreditFacility.current_limit:       credit.facility.current_limit
      # … etc
```

The `embedding` and `voyage_embedding` properties are **never written by
hand** — they are regenerated by CI from `name + definition + description`.

### 1.3 What CI does on merge to main
1. Parse every `ontology/concepts/*.yaml`.
2. For each concept, call `voyage-3-large` with `name + definition +
   description` → `voyage_embedding (vecf32(1024))`.
3. Call Jina Code v2 with the same text → `embedding (vecf32(768))`.
4. `MERGE` the `:Concept` node into FalkorDB workspace
   `responsible-technology` with all properties + both embeddings.
5. `MERGE` typed edges per the `relationships` block.
6. Apply mappings (each substrate's mappings get written to
   `concept.mappings[<substrate_id>]`).
7. **Run recall smoke tests** (see §6). Failure blocks merge.
8. Tag the deploy with the git SHA so we can roll back to a known-good
   ontology snapshot.

The CI script lives at `scripts/apply_ontology.py` (TBD — Phase 1
deliverable).

---

## 2. Process A — Domain Modeling

### 2.1 The bootstrap (v0 — already done in this engagement)

For posterity, here's how the initial 11 concepts came to be:

1. **Source materials gathered:**
   - US Patent 12,573,261 B2 (the patented mechanism)
   - RT Capital Partners' "Virtual Marker — Data Architecture
     Specification" (the eight-domain spec)
   - US gaming regulatory frameworks (NJDGE, NGCB, MGCB, ...)
   - The agent perspective: what would a Limit-Tuning agent need to
     reason over?

2. **Concept extraction** — identified the recurring nouns across all
   four sources:
   - Anchors: `Person`, `CreditFacility`
   - History: `LimitEvent`, `Drawdown`
   - Decisioning: `Rule`, `Feature`
   - Surface: `Operator`, `Binding`
   - Welfare/compliance: `RiskSignal`, `ComplianceCase`
   - Policy: `Jurisdiction`

3. **Concept refinement** — applied the **load-bearing test**: would
   removing this concept cripple the decisioning loop? Anything that
   passed survived; anything that didn't was demoted to a *field* on
   another concept. (E.g., `KycRecord` did not survive — it became
   fields on `Person`. `Device` did not survive — became fields scoped
   to a future `Session` concept if needed.)

4. **Relationship modeling** — typed edges between concepts. Edges are
   verbs that capture how decisions flow (`HOLDS`, `MUTATES`,
   `CHANGED_BY`, `OCCURRED_AT`, …). 17 edges in v0.

5. **Initial mappings** — one substrate (`rt-i2c-postgres`) seeded by
   hand against the spec's table definitions.

6. **Embedding** — VoyageAI `voyage-3-large` (1024-d) for production +
   Jina Code v2 (768-d) for cross-workspace recall (dual-embedding per
   ADR-011).

7. **Validation** — ran 7 representative recall smoke-test queries.
   This is also what caught `voyage-finance-2` underperforming
   (ADR-012) — the methodology is built into the process.

### 2.2 Adding a new concept (the checklist)

When the business introduces a new noun (e.g., `ChargebackEvent` or
`RegulatoryReport`), here's the process:

1. **Propose** — open a draft YAML file at
   `ontology/concepts/<new-concept>.yaml` with `status: active` (no
   draft state — if it's worth committing, it's worth shipping). PR
   description explains what triggered the addition.
2. **Justify with the load-bearing test:**
   - Would removing this concept cripple some decision the system needs
     to make?
   - Could this be a *field* on an existing concept instead?
   - If it becomes a node, what edges does it need? If none, it's
     probably a field.
3. **Define** — fill out the YAML fields per §1.2: definition,
   description, fields, relationships, initial mappings.
4. **Wire to existing concepts** — add the `relationships` entries.
   Update affected concepts' YAMLs (e.g., if `ChargebackEvent` is
   `CHARGED_BACK_BY → Drawdown`, also add the inverse on
   `drawdown.yaml`).
5. **Update affected agents** — if any LangGraph agents need to reason
   about this concept, update their tool surface (`get_concept(name=...)`
   already works generically; the prompts may need updates to mention
   the new concept).
6. **Update affected rules** — if existing `credit.rule` rows should
   reference this concept, update the jsonb DSL.
7. **PR review** — at least one engineer + one domain SME (Brook or RT
   principal) approves.
8. **CI applies** — on merge, the concept is in FalkorDB.
9. **Record an ADR** if architecturally significant (most concept
   additions are; document the load-bearing argument).

### 2.3 Refining an existing concept

Same process as add, but:
- Bump `schema_version` if you add/remove fields or change semantics.
- Mappings carry the version they were created against — stale mappings
  trigger re-validation (see §5).
- Embedding gets regenerated automatically by CI because the YAML
  changed.

### 2.4 Retiring a concept

Hard deletes break things. Use deprecation:

1. Set `status: deprecated` in the YAML.
2. Set `deprecated_in_favor_of: <replacement-concept-id>` (or `null` if
   genuinely going away).
3. CI keeps the `:Concept` node in FalkorDB but marks it
   `status='deprecated'`.
4. Agents reading a deprecated concept emit a warning at runtime.
5. Rules referencing a deprecated concept get flagged in the rules
   admin UI.
6. After **N quarters with no readers** (suggest 4 quarters = 1 year),
   hard-delete via a separate PR. Record an ADR.

---

## 3. Process B — Substrate Discovery

This is **per-customer, per-substrate**, run once at customer onboarding
and re-run when the customer's schema changes substantively.

### 3.1 Trigger
A new customer signs. They give us:
- Read-only credentials to their substrate (Postgres / Snowflake /
  BigQuery / Databricks / Iceberg / etc.)
- A write-allowed schema for VM to write `LimitEvent`, `Drawdown`,
  `RiskSignal` back to (e.g., `ANALYTICS.VIRTUAL_MARKER_WRITE`)
- A point-of-contact data architect on their side who will confirm
  proposed mappings

### 3.2 The Substrate-Discovery Agent (LangGraph flow)

```
ENTRY (new substrate registration)
  │
  ▼
CONNECT  ─────── tool: connect_substrate(creds) → SubstrateHandle
  │
  ▼
CATALOGUE  ──── tool: list_tables_and_columns(handle)
  │             returns: [{schema, table, column, type, comment, fk_to}, ...]
  │
  ▼
EMBED  ──────── tool: voyage_embed_code(catalogue_rows)
  │             returns: vecf32(1024) per discovered table+column descriptor
  │
  ▼
MATCH  ─────────  for each :Concept in FalkorDB:
  │                  cosine_distance(concept.voyage_embedding, candidate)
  │                  → top-K candidate columns per concept
  │
  ▼
RANK + EXPLAIN ── LLM (Qwen3.6-27b local) reviews the candidates,
  │               proposes mappings with one-sentence rationale per concept,
  │               flags concepts with no good candidate (under threshold)
  │
  ▼
HUMAN INTERRUPT ── present proposed mappings to customer's data architect
  │                via admin UI; they approve / correct / override / reject
  │                (LangGraph interrupt — graph pauses until they respond)
  │
  ▼
WRITE  ────────── tool: write_mapping(concept_id, substrate_id, mapping)
  │               persists into FalkorDB :Concept.mappings[substrate_id]
  │
  ▼
VALIDATE  ────── tool: test_query(adapter, concept, sample_query)
  │              read 10 rows through the new mapping, check type coercion,
  │              check NULL-rate is reasonable
  │
  ▼
COMMIT ────────── mark substrate live; write LangGraph checkpoint;
                  emit 'substrate.onboarded' event
```

This is **agent #7** in the family (filed under `agent-flow.md` once that
doc is updated). It uses the same audit-trail discipline as every other
agent: every mapping decision is recorded with the `agent_run_id`, the
LLM's rationale, and the human's confirmation/override.

### 3.3 What the customer sees

The customer's data architect uses an admin UI that shows, per concept:
```
Concept: Person
  Best match: ANALYTICS.CUSTOMER.DIM_PLAYER     (similarity 0.91)
    Field mappings (proposed):
      Person.id           → DIM_PLAYER.PLAYER_UUID         ✓ confirm
      Person.legal_name   → DIM_PLAYER.FULL_NAME           ✓ confirm
      Person.kyc_tier     → DIM_PLAYER.KYC_LEVEL           ✓ confirm
      Person.jurisdiction → 3 candidates:
        STATE_CODE (0.78)  ✓ confirm
        COUNTRY    (0.71)
        JURIS_FLAG (0.64)
  [ Confirm all  |  Edit field-by-field  |  Override  |  Skip concept ]
```

Concepts with no candidate above threshold (typically 0.60 with the
voyage-3-large vectors) are flagged for human attention — the customer
either points to the right place or accepts that VM will create the
missing data in the write-allowed schema.

### 3.4 What gets stored
After approval, the customer's mappings live as:

```yaml
# ontology/mappings/acme-snowflake.yaml  (auto-generated; reviewable)
substrate_id: acme-snowflake
substrate_kind: snowflake
discovered_at: 2026-08-15T14:32:11Z
discovered_by_agent_run: agent-run-acme-onboard-001
human_confirmed_by: jane.doe@acme.com
mappings:
  Person:
    table: ANALYTICS.CUSTOMER.DIM_PLAYER
    primary_key_column: PLAYER_UUID
    fields:
      Person.id: ANALYTICS.CUSTOMER.DIM_PLAYER.PLAYER_UUID
      Person.legal_name: ANALYTICS.CUSTOMER.DIM_PLAYER.FULL_NAME
      Person.kyc_tier: ANALYTICS.CUSTOMER.DIM_PLAYER.KYC_LEVEL
      Person.jurisdiction: ANALYTICS.CUSTOMER.DIM_PLAYER.STATE_CODE
  CreditFacility:
    # … etc, including an explicit "VM-managed" entry for concepts the
    # customer doesn't have a substrate match for
```

This file is committed to the repo and applied to FalkorDB by CI just
like the concept YAMLs. The customer can review their mappings in git
history at any time — auditability extends to the mapping layer, not
just the ontology.

---

## 4. Versioning & Migration

### 4.1 Per-concept schema_version
Each concept carries `schema_version: int` in its YAML. Bump rules:
- **Add a field** (additive, no semantic change) — bump version.
  Mappings keep working; new field is `null` for unmapped substrates.
- **Remove a field** — deprecate first (mark field deprecated for ≥1
  release), then bump version when removing.
- **Rename a field** — add new field with same data, deprecate old,
  bump version. Mappings update.
- **Change a field's type** — this is a breaking migration; bump
  major version (we'll need to introduce major.minor at that point).

### 4.2 Per-substrate mapping freshness
Each `mappings[<substrate_id>]` carries `created_against_schema_version`.
On concept version bump, CI runs a **mapping freshness check**:
- For each substrate, validate that the mapping still works against the
  new field set.
- If a new required field has no mapping, flag the substrate as `needs
  attention`; agents continue operating but with a warning.
- The customer's data architect gets an admin-UI prompt to confirm /
  update the mapping.

### 4.3 Concept retirement
See §2.4. Hard delete only after a quarter of zero readers.

---

## 5. Validation Gates (CI-enforced)

These run on every merge to `main`. Failure blocks merge.

### 5.1 Recall smoke tests
A YAML fixture file at `ontology/fixtures/recall-smoke-tests.yaml`
defines representative queries with their expected top-1 concepts:

```yaml
- query: "what concept represents the changes to a credit limit over time"
  expected_top1: LimitEvent
  max_distance: 0.40
- query: "the universal identity of a verified bettor"
  expected_top1: Person
  max_distance: 0.45
# … etc — currently 7 queries per ADR-012
```

CI runs these against the freshly-applied FalkorDB ontology with
`voyage-3-large` query embeddings. If any expected_top1 is wrong, or
any distance exceeds `max_distance`, **merge is blocked** and the
contributor sees the regression report.

This is the empirical test discipline from ADR-012 codified into the
pipeline. It is also what caught `voyage-finance-2` and what will catch
any future model drift, prompt regression, or accidental concept
definition damage.

### 5.2 Type coercion tests (per-substrate)
For each customer substrate, a small test reads 10 rows per concept
through the adapter and asserts:
- Required fields are non-null at expected rates
- Types coerce cleanly (UUID parses, decimal precision survives,
  enums match)
- FK integrity holds (e.g., every `CreditFacility.holder` resolves to
  a valid `Person.id`)

Failures here indicate substrate drift on the customer's side — flag
the customer for human attention; do not block merge of the ontology
itself.

### 5.3 Edge consistency
Every relationship declared in a concept's YAML must have an inverse on
the target concept's YAML (e.g., `Person → HOLDS → CreditFacility`
requires `CreditFacility ← HOLDS ← Person` in the in-edges block). CI
fails if asymmetric.

---

## 6. Roles & Ownership

| Action | Who proposes | Who approves | Who executes |
|---|---|---|---|
| Add a new concept | Data architect (Travis) | Domain SME (Brook) + 1 engineer | CI on merge |
| Refine concept fields | Engineer or data architect | 1 reviewer | CI on merge |
| Retire a concept | Data architect | Domain SME + ADR | CI on merge (status flip); hard delete = separate PR after 4 quarters |
| Onboard new customer (substrate discovery) | Customer's data architect (with VM agent assistance) | Customer's data architect (final confirm) | Substrate-Discovery agent (LangGraph) writes the mapping YAML |
| Update existing customer mapping (substrate drift) | Substrate-Discovery agent flag → customer's data architect | Customer's data architect | CI on merge of updated mapping YAML |
| Bump concept schema_version | Whoever introduces the breaking change | 1 engineer + 1 SME | CI |
| Empirical-test new embedding model | Engineer | ADR | Manual test → ADR → CI config update |

---

## 7. What's Automated vs Human

**Automated (no human in the loop):**
- Embedding generation (VoyageAI + Jina via CI)
- Applying YAML to FalkorDB (CI on merge)
- Recall smoke tests (CI gates)
- Edge consistency checks (CI)
- Per-substrate type coercion checks (scheduled, post-merge)
- Mapping freshness alerts on schema_version bump

**Human in the loop (mandatory):**
- Concept add / refine / retire — PR review required
- Substrate mapping confirmation — customer's data architect approves
  every concept's mapping at onboarding (the Substrate-Discovery agent
  *proposes*, the human *commits*)
- Empirical model selection — every embedding model swap requires the
  ADR-012 head-to-head test discipline

**LLM-assisted (agent proposes, human confirms):**
- Substrate discovery (the agent's whole job)
- Mapping drift detection narratives ("the column you used to map
  Person.kyc_tier was renamed last week")

---

## 8. What This Document Is Not

- It does not specify the CI pipeline implementation (a Phase-1
  deliverable; lives in `scripts/apply_ontology.py` once written).
- It does not exhaustively enumerate every concept field — that's in
  the YAML files themselves and in `architecture.md` §3.
- It does not commit to a specific admin UI for the customer's
  data architect — Phase 2 work; could be a small React app, could be
  a CLI for v1 if speed matters.
- It does not pre-decide which concepts will be added in the future —
  the load-bearing test in §2.2 is the gate, not an a-priori list.
