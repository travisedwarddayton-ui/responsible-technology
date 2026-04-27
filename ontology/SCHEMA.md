# FalkorDB Schema — Virtual Marker™ Rules Engine

This is the **DDL** for the Virtual Marker rules engine subgraph in
FalkorDB (graph `workbench_memory`, workspace `responsible-technology`).
FalkorDB is schema-flexible at the storage layer — declaring intent
explicitly here protects the integrity contract that `decisions.md`
ADR-014 depends on.

Apply with: `python3 ontology/_ddl_apply.py` (idempotent).

---

## 1. Node labels

### Definitions (FalkorDB-native, source of truth)

| Label | Merge key | Purpose | Required properties |
|---|---|---|---|
| `:Rule` | `(id, workspace)` | Decision logic | `id, name, version, status, tier, effect, priority, condition_dsl, threshold_provenance, description, embedding` |
| `:ReasonCode` | `(code, workspace)` | Explanation token (ECOA Reg B notice-grade) | `code, description, ecoa_category, embedding` |
| `:Reference` | `(id, workspace)` | External authority cited by rules | `id, source, title, summary, embedding` |
| `:Jurisdiction` | `(code, workspace)` | Regulatory scope | `code, name, regulator` |
| `:Concept` | `(name, workspace)` | 11-node agent-facing ontology | `name, description, embedding` |
| `:ConceptRef` | `(path, workspace)` | Feature-path placeholder (e.g. `feature.deposit_calendar_density_30d`) | `path` |
| `:RuleOverride` | `(rule_id, operator_id)` | Per-operator threshold tightening | `rule_id, operator_id, threshold_overrides, effective_from, approved_by` |
| `:RuleProposal` | `(id, workspace)` | Tier-3-agent-suggested rule | `id, candidate_name, candidate_condition_dsl, status, agent_run_id` |
| `:SpecRequirement` | `(id, workspace)` | PDF spec mirror (domains, tables, principles, events, stages, decisions) | `id, kind, name, spec_section, summary, embedding` |
| `:Workspace` | `id` | Tenant partition root | `id` |

### State + history (Postgres, NOT FalkorDB — see arch §1)

`credit.facility`, `credit.limit_event`, `credit.drawdown`,
`wallet.account`, `wallet.ledger_entry`, `wallet.hold` live in
**Postgres**. Schemas are spec'd in
`docs/rules-engine-architecture.md` §1 + the source PDF §3.

---

## 2. Edge types

### Rule subgraph

| Edge | From → To | Cardinality | Meaning |
|---|---|---|---|
| `READS` | `:Rule → :Concept` / `:ConceptRef` | many | Rule's condition references this signal |
| `MUTATES` | `:Rule → :Concept` | many (only mutating effects) | Rule's effect changes this entity |
| `CARRIES` | `:Rule → :ReasonCode` | exactly 1 per rule | Reason code emitted on fire |
| `GOVERNED_BY` | `:Rule → :Jurisdiction` | 1+ | Rule's regulatory scope |
| `CITES` | `:Rule → :Reference` | 1+ | Threshold authority citation |
| `SUPERSEDES` | `:Rule → :Rule` | 0..1 | New version replaces old (for replay) |
| `OVERRIDES` | `:RuleOverride → :Rule` | 1 | Operator-specific tightening |
| `PROPOSED_BY` | `:RuleProposal → :Agent` | 1 | Tier-3 origin of candidate |

### Spec subgraph

| Edge | From → To | Meaning |
|---|---|---|
| `BELONGS_TO` | `:SpecRequirement(table) → :SpecRequirement(domain)` | Table belongs to one of 8 domains |
| `REALIZES` | `:SpecRequirement(table) → :Concept` | Spec table maps onto agent ontology |
| `DEPENDS_ON` | `:SpecRequirement(build_stage) → :SpecRequirement(build_stage)` | Build sequencing |
| `EMITTED_FROM` | `:SpecRequirement(event_topic) → :SpecRequirement(table)` | Reserved for future seed |

### Workspace partitioning

| Edge | From → To | Meaning |
|---|---|---|
| `CONTAINS` | `:Workspace → *` | Tenant root contains every workspace-scoped node |

---

## 3. Indexes

### Vector indexes (Jina Code v2, 768 dim, cosine similarity)

Required so `db.idx.vector.queryNodes` returns results. Without them,
`embedding` is written but recall is **silent** — no error, no results.

| Label | Index | Status |
|---|---|---|
| `:Rule` | `(embedding)` 768d cosine | required |
| `:ReasonCode` | `(embedding)` 768d cosine | required |
| `:Reference` | `(embedding)` 768d cosine | required |
| `:Concept` | `(embedding)` 768d cosine | inherited from mem-mcp |
| `:SpecRequirement` | `(embedding)` 768d cosine | required |

### Range indexes (for fast MERGE + lookup)

Required *before* UNIQUE constraints can be declared (FalkorDB rejects
constraint without supporting exact-match index).

| Label | Indexed properties |
|---|---|
| `:Rule` | `id`, `workspace`, `name`, `status`, `tier` |
| `:ReasonCode` | `code`, `workspace` |
| `:Reference` | `id`, `source`, `workspace` |
| `:Jurisdiction` | `code`, `workspace` |
| `:Concept` | `name`, `workspace` |
| `:ConceptRef` | `path`, `workspace` |
| `:SpecRequirement` | `id`, `kind`, `workspace` |

---

## 4. Constraints

UNIQUE constraints — declared via FalkorDB `GRAPH.CONSTRAINT CREATE`.
Each requires its supporting range index to exist first.

| Label | Constraint | Why |
|---|---|---|
| `:Rule` | UNIQUE `(id)` | One canonical row per rule version per workspace |
| `:ReasonCode` | UNIQUE `(code)` | Code is the contract surface for `credit.limit_event.reason_code` |
| `:Reference` | UNIQUE `(id)` | One row per cited authority |
| `:Jurisdiction` | UNIQUE `(code)` | One row per regulator |
| `:SpecRequirement` | UNIQUE `(id)` | One row per spec element |

> **Note on workspace**: FalkorDB `GRAPH.CONSTRAINT` is *graph-scoped*,
> not workspace-scoped. Because we compose `(id, workspace)` as the
> logical merge key in the seeders, the UNIQUE-on-`id` constraint is
> safe so long as IDs are globally unique strings (e.g. `R023`,
> `playtech_moh_2021`, `LOSS_CHASE`) — which they are by design.

---

## 5. How to apply

```bash
# Idempotent — safe to re-run
python3 ontology/_ddl_apply.py
```

The applicator:

1. Creates vector indexes (catches "already exists" as success)
2. Creates range indexes (catches "already exists" as success)
3. Creates UNIQUE constraints in dependency order (range index first)
4. Verifies all expected indexes + constraints exist
5. Exits non-zero on any missing artefact

CI runs this on every merge to `main` to guarantee the live FalkorDB
schema matches the version in git.

---

## 6. The integrity contract

Together with `docs/rules-engine-architecture.md` §12 (seeding) and
§12.8 (verification queries), this DDL gives:

> **Every active rule has a verifiable lineage from YAML → indexed,
> constrained, embedded node in FalkorDB → DragonflyDB hot-path cache.**
>
> Any drift between YAML, FalkorDB schema, indexes, or constraints is
> CI-detectable. Auditability by construction depends on this chain
> being deterministic. The DDL is the schema half of that contract;
> the seeders are the data half.
