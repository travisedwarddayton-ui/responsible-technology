---
spec_id: P2-16
gap_section: "SQ3: data residency / multi-region"
priority: P2
item_type: infra_change
affected_files:
  - docs/decisions.md   # ADR
affected_tests: []
blocked_by:
  - P2-14   # hosting topology must be set before regional sharding
---

# P2-16 — Multi-region / data residency (SQ3)

## Problem

`person_router` shards by person_id, not by country/jurisdiction.
GDPR Article 44 (transfers outside EEA), UKGC (UK-only player data),
NJDGE / state regulators (operator-state residency requirements) all
demand data residency that the current single-region deployment
cannot promise.

## Routing

`item_type: infra_change` — multi-region is a multi-quarter platform
commitment. Routes to human_review. Three viable models:

| Model | Description | Best when |
|---|---|---|
| **Cell-based (one region per cell)** | Each regulatory cell is a full stack (RDS + ECS + cache + warehouse). Person belongs to one cell forever. | High compliance; low cross-cell traffic |
| **Region-keyed sharding** | Single global stack with regional shards per `country_of_residence`. Person router routes by country. | Moderate compliance; some cross-region queries OK |
| **Global with regional read replicas** | Single primary; regional read replicas for low-latency reads. Writes cross regions. | Lowest compliance bar; best UX |

**Recommendation:** Cell-based for EU + UK (hard residency); regional
read replicas for US states (federal layer + state overlay). This is
a hybrid model honoring the strictest regulators first.

## Cells (initial set)

| Cell | Regulators | Notes |
|---|---|---|
| eu-west-1 | GDPR (EU), GamCare advisory | UK and EU |
| us-east-1 | NJDGE, MA, NY, IL, OK, federal | Operating Northeast US |
| us-west-2 | NV, CA, federal | West Coast |

## Engineering once decided

### Edit 1 — `platform.person_registry` add `cell_id`

```sql
ALTER TABLE platform.person_registry
  ADD COLUMN cell_id TEXT NOT NULL DEFAULT 'us-east-1';
```

Existing rows are tagged with their inferred cell from
`identity.person.country_of_residence`.

### Edit 2 — `vm.router.person_router`

Add a cell-selection step before DB selection. If the requesting
node is in a different cell than the person's cell, return 451 (legal)
or proxy via a cross-cell gateway (Phase C).

### Edit 3 — operator-cell mapping in `ref.operator_contracts`

Operators that cross multiple cells (large global brands) get one
binding per cell. Operator API endpoints accept `?cell=us-east-1`
to disambiguate.

## Acceptance criteria

For the human reviewer:

1. Person data never leaves its cell except through audited cross-cell
   gateway calls.
2. Audit chain (`audit.event_log` + `audit.daily_anchor`) is
   per-cell; daily merkle anchors are per-cell on S3 Object Lock
   buckets with regional pinning.
3. SQ3 closes — spec marks status: decided with the chosen model.

## Invariants

- I1. Existing single-cell deployments continue to work; multi-cell
  is opt-in per `cell_id`.
- I2. Cross-cell queries (analytics, compliance reporting) go through
  the cross-cell gateway with explicit purpose binding.

## Tests

Integration only; out of scope for unit tests.

## Rollback

Per-cell rollback by reverting the cell's stack. Cross-cell gateway
can be disabled independently.

## Risks

- **R1.** Cost: N cells means N × (RDS Multi-AZ + ECS + cache). Even
  small cells have $1k/mo floors. Mitigation: start with 2 cells
  (EU + US) and grow only on regulatory demand.
- **R2.** Cell migration is hard — a person who moves country needs
  their data re-located. Define the policy before launch.
- **R3.** Analytical warehouse (P2-15) per-cell or central? If
  central, cross-region replication brings GDPR back in. Decide
  jointly with P2-15.
