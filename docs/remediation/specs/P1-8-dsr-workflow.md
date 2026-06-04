---
spec_id: P1-8
gap_section: "P-6: T_COMPLIANCE_DSR fulfillment workflow"
priority: P1
item_type: code_proposal
affected_files:
  - src/vm/workflows/dsr/__init__.py        # NEW
  - src/vm/workflows/dsr/state.py           # NEW
  - src/vm/workflows/dsr/graph.py           # NEW
  - src/vm/workflows/dsr/nodes/             # NEW dir
  - src/vm/service/api.py
affected_tests:
  - tests/test_dsr_workflow.py              # NEW
blocked_by: []
---

# P1-8 — DSR (Data Subject Request) fulfillment workflow

## Problem

`compliance.dsr` table exists (5 enum types: access | rectification |
erasure | portability | restriction); `scripts/forget_person.py`
implements erasure inline. No LangGraph orchestrates the full DSR
lifecycle: intake → classify → fetch evidence → produce artifact →
log to audit chain → notify subject. GDPR Article 12 demands acting
within 30 days; we have no SLA tracking.

## Topology

```
START → dsr_intake → dsr_classify → dsr_collect_evidence →
        ┌─────────[access | portability]──→ dsr_produce_artifact ──┐
        │                                                          │
        ├─[rectification]──→ dsr_apply_changes ────────────────────┤
        │                                                          │
        ├─[erasure]──→ dsr_run_forget_person ──────────────────────┤
        │                                                          │
        └─[restriction]──→ dsr_set_processing_flag ────────────────┤
                                                                   ↓
                                                        dsr_notify_subject
                                                                   ↓
                                                        dsr_emit_audit
                                                                   ↓
                                                                  END
```

Conditional edge after `dsr_classify` routes on `request_type`.

## Change-list

### Edit 1 — new `src/vm/workflows/dsr/state.py`

`DSRState` TypedDict: dsr_id, person_id, request_type, submitted_at,
sla_due_at, classification_notes, evidence_refs (list[str]),
response_artefact_ref (str), notification_sent_at, error.

### Edit 2 — new nodes under `src/vm/workflows/dsr/nodes/`

- `intake.py`: INSERT a compliance.dsr row; compute sla_due_at = submitted + 30 days.
- `classify.py`: validate `request_type`; check person exists.
- `evidence.py`: SQL across identity / wallet / credit / activity / rg —
  collect everything we hold about person_id. Encrypted refs use
  vm.compliance.vault.read_for_dsr.
- `produce_artifact.py`: write a JSON/PDF bundle to
  `compliance.dsr_artefacts/<dsr_id>.json` with signed manifest.
- `apply_changes.py` (rectification): typed update against
  `identity.person` mutable fields only.
- `run_forget_person.py` (erasure): wraps the existing
  `scripts/forget_person.py` logic as an in-graph node.
- `set_processing_flag.py` (restriction): UPDATE
  identity.person SET processing_restricted = true.
- `notify.py`: write a row to `compliance.dsr_notification` with
  contact channel + send timestamp.
- `audit.py`: append_event into audit.event_log.

### Edit 3 — `src/vm/workflows/dsr/graph.py`

`build_dsr_graph()` matching `phase_a/graph.py` style.

### Edit 4 — `src/vm/service/api.py`

New endpoints under `/v1/compliance/dsr/`:
- POST `/`: intake (returns dsr_id + sla_due_at)
- GET `/{dsr_id}`: status + fulfilled artifact reference

## Acceptance criteria

1. Each of 5 `request_type`s drives the graph to a terminal state.
2. `sla_due_at` is set at intake and is queryable to surface SLA breaches.
3. `audit.event_log` carries one row per DSR lifecycle event
   (intake / classify / artifact / notify).
4. Erasure path produces the same DB state as `scripts/forget_person.py`.
5. Access/portability artifact is a single file containing every row
   keyed by person_id across all schemas.
6. Restriction path sets `identity.person.processing_restricted = true`;
   subsequent reads from non-essential surfaces fail closed.

## Invariants

- I1. `tests/test_provision_and_forget.py` continues to pass (erasure
  behaviour preserved).
- I2. Audit chain re-verifies after the workflow runs.
- I3. No DSR action runs outside the workflow (no scripts/forget_person.py
  bypass paths added).

## New tests

`tests/test_dsr_workflow.py` — one test per request_type + SLA + audit.

## Rollback

- Drop the new workflow package + revert api.py changes.
- DB schema unchanged; rollback is single-commit revert.

## Risks

- **R1.** Erasure deletes person data permanently. If the workflow
  misclassifies an access request as erasure, data is lost. Mitigation:
  classify is deterministic on request_type enum; rectification and
  erasure require the subject's explicit consent token verified at intake.
- **R2.** SLA tracking surface (queries that find breached DSRs)
  needs an external dashboard / cron alert; out of scope for this PR.
