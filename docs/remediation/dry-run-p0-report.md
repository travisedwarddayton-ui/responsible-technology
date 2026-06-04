# Remediation dry-run report — P0

**Run ID:** `20260604T150445Z`
**Gap analysis SHA:** `a1d06c85884a08ec5fe7b92d09025ab06e19695d74d4ccab164320350a780355`
**Mode:** dry-run (no working-tree writes)


## Predicted coverage delta

Baseline (from docs/gap-analysis.md):
- ✅ 66 covered · 🟡 15 partial · ❌ 21 missing · 🅳 7 deferred

| After tier | ✅ | 🟡 | ❌ | 🅳 | items applied | items blocked |
|---|---:|---:|---:|---:|---:|---:|
| P0 | 71 | 14 | 17 | 7 | 5 | 1 |
| P1 | 77 | 14 | 11 | 7 | 6 | 0 |
| P2 | 77 | 14 | 11 | 7 | 0 | 5 |

Predicted at end of P2: **77/109 items resolved** (71%) + 6 routed to human review.
## Summary

| Tier | total | done | quarantined | blocked | pending |
|---|---:|---:|---:|---:|---:|
| P0 | 6 | 5 | 0 | 1 | 0 |
| P1 | 6 | 6 | 0 | 0 | 0 |
| P2 | 5 | 0 | 0 | 5 | 0 |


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


## P1 items

### P1-10 — OC-2 follow-through: generate Python + JS SDKs from OpenAPI

- **id:** `eb884f123a788cc2`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P1-10-generate-sdks.md`
- **affected files:** .github/workflows/sdk-publish.yml, scripts/generate_sdks.sh, sdks/python/, sdks/typescript/, pyproject.toml
- **affected tests:** tests/test_sdk_python_import.py
- **blocked_by:** none
- **acceptance criteria:** 5 items
- **invariants:** 2 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - classifier: declared=code_proposal, heuristic=infra_change (kept declared)
  - load_target_context: 5 files, 1 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P1-11 — P-5: PL4 cache invalidation (Dragonfly pub/sub + bloom)

- **id:** `a5df0b11102a16a9`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P1-11-cache-invalidation.md`
- **affected files:** src/vm/features/cache.py, src/vm/governor/nodes/effects.py, src/vm/service/auth.py, src/vm/governor/denylist.py
- **affected tests:** tests/test_cache_invalidation.py, tests/test_denylist_bloom.py
- **blocked_by:** none
- **acceptance criteria:** 4 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - load_target_context: 4 files, 2 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P1-12 — P-2: extend RLS to wallet.*, activity.*, rg.* boundaries

- **id:** `c65d1d3620d009a6`
- **status:** `done`
- **routed to:** `schema_migration`
- **spec:** `docs/remediation/specs/P1-12-rls-extension.md`
- **affected files:** src/vm/db/schema.sql, scripts/migrations/, src/vm/compliance/purpose.py
- **affected tests:** tests/test_purpose_rls.py, tests/test_rls_wallet_activity_rg.py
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

### P1-7 — P-3: S3 Object Lock for audit.daily_anchor.external_witness (Spec §6.5 P5)

- **id:** `4171507176371fa7`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P1-7-s3-object-lock-merkle.md`
- **affected files:** src/vm/audit/merkle.py, scripts/witness_anchor_to_s3.py, docs/decisions.md
- **affected tests:** tests/test_merkle.py, tests/test_witness_s3.py
- **blocked_by:** none
- **acceptance criteria:** 5 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - load_target_context: 3 files, 2 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P1-8 — P-6: T_COMPLIANCE_DSR fulfillment workflow

- **id:** `cd78509541a13adf`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P1-8-dsr-workflow.md`
- **affected files:** src/vm/workflows/dsr/__init__.py, src/vm/workflows/dsr/state.py, src/vm/workflows/dsr/graph.py, src/vm/workflows/dsr/nodes/, src/vm/service/api.py
- **affected tests:** tests/test_dsr_workflow.py
- **blocked_by:** none
- **acceptance criteria:** 6 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - load_target_context: 5 files, 1 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done

### P1-9 — SO-2: intervention workflows for rg.harm_signal

- **id:** `e40ce6386ea44a26`
- **status:** `done`
- **routed to:** `code_proposal`
- **spec:** `docs/remediation/specs/P1-9-intervention-workflow.md`
- **affected files:** src/vm/workflows/intervention/__init__.py, src/vm/workflows/intervention/state.py, src/vm/workflows/intervention/graph.py, src/vm/workflows/intervention/nodes/, src/vm/db/schema.sql
- **affected tests:** tests/test_intervention_workflow.py
- **blocked_by:** none
- **acceptance criteria:** 6 items
- **invariants:** 3 items
- **verify plan:** 4 stages — lint, typecheck, test, invariants
- **dry-run verdict:** `True` (mode=dry_run)
- **history:**
  - classifier: declared=code_proposal, heuristic=schema_migration (kept declared)
  - load_target_context: 5 files, 1 tests
  - qwen_proposal_node: verify_plan emitted
  - apply_change: dry-run no-op
  - verify: dry-run; report synthesised
  - record_success: status=done


## P2 items

### P2-13 — M-1: §7 canonical Kafka event topics (broker selection + outbox)

- **id:** `07d37f185af1cca2`
- **status:** `blocked`
- **routed to:** `infra_change`
- **spec:** `docs/remediation/specs/P2-13-eventing-backbone.md`
- **affected files:** docs/decisions.md, src/vm/db/schema.sql, src/vm/eventing/, src/vm/governor/nodes/effects.py, src/vm/workflows/phase_d/nodes/common.py
- **affected tests:** tests/test_outbox.py, tests/test_event_topics.py
- **blocked_by:** none
- **acceptance criteria:** 5 items
- **invariants:** 3 items
- **verify plan:** 0 stages — 
- **dry-run verdict:** `None` (mode=None)
- **history:**
  - classifier: declared=infra_change, heuristic=schema_migration (kept declared)
  - load_target_context: 5 files, 2 tests
  - human_review_node: status=blocked

### P2-14 — §4.1 single-instance topology / OC-3 99.99% SLA

- **id:** `d8b11950f0107234`
- **status:** `blocked`
- **routed to:** `infra_change`
- **spec:** `docs/remediation/specs/P2-14-aws-hosting.md`
- **affected files:** none
- **affected tests:** none
- **blocked_by:** none
- **acceptance criteria:** 7 items
- **invariants:** 3 items
- **verify plan:** 0 stages — 
- **dry-run verdict:** `None` (mode=None)
- **history:**
  - load_target_context: 0 files, 0 tests
  - human_review_node: status=blocked

### P2-15 — SQ1: analytical warehouse (Postgres + ClickHouse / BigQuery)

- **id:** `0ae724a93e8c8dea`
- **status:** `blocked`
- **routed to:** `infra_change`
- **spec:** `docs/remediation/specs/P2-15-analytical-warehouse.md`
- **affected files:** docs/decisions.md
- **affected tests:** none
- **blocked_by:** P2-13
- **acceptance criteria:** 4 items
- **invariants:** 2 items
- **verify plan:** 0 stages — 
- **dry-run verdict:** `None` (mode=None)
- **history:**
  - classifier: declared=infra_change, heuristic=doc_edit (kept declared)
  - load_target_context: 1 files, 0 tests
  - human_review_node: status=blocked

### P2-16 — SQ3: data residency / multi-region

- **id:** `b935dcb09229b9be`
- **status:** `blocked`
- **routed to:** `infra_change`
- **spec:** `docs/remediation/specs/P2-16-multi-region.md`
- **affected files:** docs/decisions.md
- **affected tests:** none
- **blocked_by:** P2-14
- **acceptance criteria:** 3 items
- **invariants:** 2 items
- **verify plan:** 0 stages — 
- **dry-run verdict:** `None` (mode=None)
- **history:**
  - classifier: declared=infra_change, heuristic=doc_edit (kept declared)
  - load_target_context: 1 files, 0 tests
  - human_review_node: status=blocked

### P2-17 — SO-1: SOC 2 Type II program substrate

- **id:** `fc1c2d75593d86d0`
- **status:** `blocked`
- **routed to:** `infra_change`
- **spec:** `docs/remediation/specs/P2-17-soc-2-program.md`
- **affected files:** docs/decisions.md
- **affected tests:** none
- **blocked_by:** P2-14
- **acceptance criteria:** 3 items
- **invariants:** 2 items
- **verify plan:** 0 stages — 
- **dry-run verdict:** `None` (mode=None)
- **history:**
  - classifier: declared=infra_change, heuristic=doc_edit (kept declared)
  - load_target_context: 1 files, 0 tests
  - human_review_node: status=blocked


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
    "n_items": 17
  },
  {
    "node": "prioritize_queue",
    "current_tier": "P0",
    "p0": 6,
    "p1": 6,
    "p2": 5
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
    "node": "tier_dispatcher",
    "tier": "P1"
  },
  {
    "node": "fan_out_workers",
    "tier": "P1",
    "started": 6
  },
  {
    "node": "emit_audit",
    "spec_id": "P1-10",
    "item_id": "eb884f123a788cc2",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "2f1fa6bce0430651",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P1-11",
    "item_id": "a5df0b11102a16a9",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "9b29c54578ab0899",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P1-12",
    "item_id": "c65d1d3620d009a6",
    "item_type": "schema_migration",
    "status": "done",
    "content_hash": "940485f26ae11231",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P1-7",
    "item_id": "4171507176371fa7",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "c69eff0bdf471829",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P1-8",
    "item_id": "cd78509541a13adf",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "5c98e7285c1aa137",
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P1-9",
    "item_id": "e40ce6386ea44a26",
    "item_type": "code_proposal",
    "status": "done",
    "content_hash": "23413d90f401da48",
    "dry_run": true
  },
  {
    "node": "process_tier",
    "tier": "P1"
  },
  {
    "node": "aggregate_results",
    "completed": 11,
    "quarantined": 0,
    "blocked": 1
  },
  {
    "node": "tier_dispatcher",
    "tier": "P2"
  },
  {
    "node": "fan_out_workers",
    "tier": "P2",
    "started": 5
  },
  {
    "node": "emit_audit",
    "spec_id": "P2-13",
    "item_id": "07d37f185af1cca2",
    "item_type": "infra_change",
    "status": "blocked",
    "content_hash": null,
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P2-14",
    "item_id": "d8b11950f0107234",
    "item_type": "infra_change",
    "status": "blocked",
    "content_hash": null,
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P2-15",
    "item_id": "0ae724a93e8c8dea",
    "item_type": "infra_change",
    "status": "blocked",
    "content_hash": null,
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P2-16",
    "item_id": "b935dcb09229b9be",
    "item_type": "infra_change",
    "status": "blocked",
    "content_hash": null,
    "dry_run": true
  },
  {
    "node": "emit_audit",
    "spec_id": "P2-17",
    "item_id": "fc1c2d75593d86d0",
    "item_type": "infra_change",
    "status": "blocked",
    "content_hash": null,
    "dry_run": true
  },
  {
    "node": "process_tier",
    "tier": "P2"
  },
  {
    "node": "aggregate_results",
    "completed": 11,
    "quarantined": 0,
    "blocked": 6
  },
  {
    "node": "open_pr_for_tier",
    "tier": "P2",
    "dry_run": true,
    "branch": "gap-closure/p0-dry-run"
  },
  {
    "node": "summarize",
    "completed": 11,
    "quarantined": 0,
    "blocked": 6
  }
]
```