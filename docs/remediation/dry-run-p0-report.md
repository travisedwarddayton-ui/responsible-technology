# Remediation dry-run report — P0

**Run ID:** `20260604T142056Z`
**Gap analysis SHA:** `a1d06c85884a08ec5fe7b92d09025ab06e19695d74d4ccab164320350a780355`
**Mode:** dry-run (no working-tree writes)


## Predicted coverage delta

Baseline (from docs/gap-analysis.md):
- ✅ 66 covered · 🟡 15 partial · ❌ 21 missing · 🅳 7 deferred

| After tier | ✅ | 🟡 | ❌ | 🅳 | items applied | items blocked |
|---|---:|---:|---:|---:|---:|---:|
| P0 | 71 | 14 | 17 | 7 | 5 | 1 |
| P1 | 71 | 14 | 17 | 7 | 0 | 0 |
| P2 | 71 | 14 | 17 | 7 | 0 | 0 |

Predicted at end of P2: **71/109 items resolved** (65%) + 1 routed to human review.
## Summary

| Tier | total | done | quarantined | blocked | pending |
|---|---:|---:|---:|---:|---:|
| P0 | 6 | 5 | 0 | 1 | 0 |
| P1 | 0 | 0 | 0 | 0 | 0 |
| P2 | 0 | 0 | 0 | 0 | 0 |


## P0 items

### P0-1 — Patent Claim 1 steps (d)-(g)

- **id:** `9d797e00a66b550c`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P0-1-patent-claim1-waterfall.md`
- **affected files:** src/vm/service/api.py
- **affected tests:** tests/test_authorise_waterfall.py, tests/test_simulate_endpoint.py
- **blocked_by:** none
- **acceptance criteria:** 9 items
- **invariants:** 6 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - load_target_context: 1 files, 2 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P0-2 — Documentation drift (SQ6, P1 wording, PL2 wording, §7 wording)

- **id:** `ad852cec095588b1`
- **status:** `done`
- **routed to:** `doc_edit`
- **spec:** `docs/remediation/specs/P0-2-spec-doc-drift.md`
- **affected files:** ontology/spec-requirements/_v1_spec_requirements.yaml
- **affected tests:** tests/test_ontology_concepts.py
- **blocked_by:** none
- **acceptance criteria:** 6 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - load_target_context: 1 files, 1 tests
  - mechanical_edit_node: parsed 3 diff blocks
  - mechanical_edit_node: dry-run; no writes
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P0-3 — OC-1 (ML-driven), OC-2 (SDKs), OC-3 (99.99% SLA)

- **id:** `bdbee70696075e59`
- **status:** `blocked`
- **routed to:** `human_review`
- **spec:** `docs/remediation/specs/P0-3-marketing-copy.md`
- **affected files:** none
- **affected tests:** none
- **blocked_by:** none
- **acceptance criteria:** 4 items
- **invariants:** 1 items
- **verify plan:** 0 stages — 
- **dry-run verdict:** `None` (mode=None)
- **history:**
  - load_target_context: 0 files, 0 tests
  - human_review_node: status=blocked

### P0-4 — M-2: ref.operator_contracts table

- **id:** `37ec94b22e20c12b`
- **status:** `done`
- **routed to:** `schema_migration`
- **spec:** `docs/remediation/specs/P0-4-ref-operator-contracts.md`
- **affected files:** src/vm/db/schema.sql, scripts/migrations/, ontology/spec-requirements/_v1_spec_requirements.yaml
- **affected tests:** tests/test_migration_drift.py, tests/test_ref_operator_contracts.py
- **blocked_by:** none
- **acceptance criteria:** 6 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - load_target_context: 3 files, 2 tests
  - schema_migration_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P0-5 — M-3: rt_capital.exclusivity feature flag (PM4)

- **id:** `dc6142b899586dce`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P0-5-rt-capital-exclusivity.md`
- **affected files:** scripts/migrations/, src/vm/workflows/phase_a/nodes/a4_*.py, scripts/bootstrap.py
- **affected tests:** tests/test_exclusivity_flag.py, tests/test_phase_a_*.py
- **blocked_by:** none
- **acceptance criteria:** 6 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - classifier: declared=code_proposal, heuristic=schema_migration (kept declared)
  - load_target_context: 3 files, 2 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P0-6 — Patent §1.2: Claims 2-10 unknown

- **id:** `e11a9701fe9270b6`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P0-6-pull-claims-2-10.md`
- **affected files:** docs/us-12573261-b2.md, docs/gap-analysis.md
- **affected tests:** none
- **blocked_by:** none
- **acceptance criteria:** 5 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - classifier: declared=code_proposal, heuristic=doc_edit (kept declared)
  - load_target_context: 2 files, 0 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done


## Audit events

```json
[
  {
    "node": "load_gap_analysis",
    "sha": "a1d06c85884a08ec5fe7b92d09025ab06e19695d74d4ccab164320350a780355",
    "path": "docs/gap-analysis.md"
  },
  {
    "node": "extract_and_classify",
    "n_items": 6
  },
  {
    "node": "prioritize_queue",
    "current_tier": "P0",
    "p0": 6,
    "p1": 0,
    "p2": 0
  },
  {
    "node": "tier_dispatcher",
    "tier": "P0"
  },
  {
    "node": "fan_out_workers",
    "tier": "P0",
    "started": 6
  },
  {
    "node": "emit_audit",
    "spec_id": "P0-1",
    "item_id": "9d797e00a66b550c",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "6ab1ac557b83c656",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P0-2",
    "item_id": "ad852cec095588b1",
    "item_type": "doc_edit",
    "status": "done",
    "content_hash": "2af09da425d83c02",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P0-3",
    "item_id": "bdbee70696075e59",
    "item_type": "human_review",
    "status": "blocked",
    "content_hash": null,
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P0-4",
    "item_id": "37ec94b22e20c12b",
    "item_type": "schema_migration",
    "status": "done",
    "content_hash": "0d55cd7deab3e371",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P0-5",
    "item_id": "dc6142b899586dce",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "4e2799bb55cdb2a9",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P0-6",
    "item_id": "e11a9701fe9270b6",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "88eb6b85bbaa6b96",
    "dry_run": true
  },
  {
    "node": "process_tier",
    "tier": "P0"
  },
  {
    "node": "aggregate_results",
    "completed": 5,
    "quarantined": 0,
    "blocked": 1
  },
  {
    "node": "open_pr_for_tier",
    "tier": "P0",
    "dry_run": true,
    "branch": "gap-closure/p0-dry-run"
  },
  {
    "node": "summarize",
    "completed": 5,
    "quarantined": 0,
    "blocked": 1
  }
]
```