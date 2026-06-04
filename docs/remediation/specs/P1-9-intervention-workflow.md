---
spec_id: P1-9
gap_section: "SO-2: intervention workflows for rg.harm_signal"
priority: P1
item_type: code_proposal
affected_files:
  - src/vm/workflows/intervention/__init__.py    # NEW
  - src/vm/workflows/intervention/state.py       # NEW
  - src/vm/workflows/intervention/graph.py       # NEW
  - src/vm/workflows/intervention/nodes/         # NEW dir
  - src/vm/db/schema.sql                         # adds rg.intervention table
affected_tests:
  - tests/test_intervention_workflow.py          # NEW
blocked_by: []
---

# P1-9 — Intervention workflow (orchestrated response to harm signals)

## Problem

`rg.harm_signal` rows are written when behavioral risk thresholds
breach; `governor.regulate_tier2` may emit a soft effect (alert /
require_review). There is NO orchestrated outreach: no contact attempt,
no escalation ladder, no engagement assessment, no case closure.
WagerTrust marketing says "intervention workflows" — substrate exists,
orchestration does not.

## Topology

```
START → load_signal → check_history → classify_severity
              ↓
   ┌────[info|low]─────→ log_only ───┐
   │                                  │
   ├────[medium]──────→ schedule_message_to_subject ──┐
   │                                                   │
   ├────[high]────────→ attempt_contact ──[OK]────────┤
   │                          ↓ [failed]              │
   │                       escalate_to_case ─────────┤
   │                                                  │
   └────[critical]────→ open_case_immediate ──────────┤
                                                      ↓
                                            schedule_followup
                                                      ↓
                                            assess_engagement (24h-7d later)
                                                      ↓
                                                  close_or_escalate
                                                      ↓
                                                emit_audit → END
```

Three timeboxes (schedule_followup pauses; LangGraph durable execution
via the Postgres checkpointer handles the wait).

## Change-list

### Edit 1 — `src/vm/db/schema.sql` (D6 block)

```sql
CREATE TABLE IF NOT EXISTS rg.intervention (
  intervention_id  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  signal_id        UUID NOT NULL REFERENCES rg.harm_signal(signal_id),
  person_id        UUID NOT NULL REFERENCES identity.person(person_id),
  severity         rg.harm_severity_t NOT NULL,
  state            TEXT NOT NULL CHECK (state IN (
    'opened','message_scheduled','message_sent','contact_attempted',
    'engaged','escalated','closed'
  )),
  opened_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at        TIMESTAMPTZ,
  followup_due_at  TIMESTAMPTZ,
  outcome          TEXT,
  case_id          UUID REFERENCES compliance.case(case_id)
);
```

### Edit 2 — workflow module (matching `phase_a` style)

State: `intervention_id`, `signal_id`, `person_id`, `severity`,
`history` (list of state transitions with timestamps), `case_id`, `error`.

Nodes:
- `load_signal`, `check_history`, `classify_severity`
- `log_only`, `schedule_message_to_subject`, `attempt_contact`
- `open_case_immediate`, `escalate_to_case`
- `schedule_followup`, `assess_engagement`, `close_or_escalate`
- `emit_audit`

### Edit 3 — wire to governor

`governor.compute_effects` emits an `INTERVENTION_REQUESTED` event on
Tier-2 soft-effect rule fires; a worker subscribes and starts the
intervention graph with `signal_id` as the trigger.

## Acceptance criteria

1. info/low severity → log_only branch; no DB writes beyond
   `rg.intervention(state='closed')` immediately.
2. medium severity → schedule_message_to_subject → followup_due_at set
   to now + 24h.
3. high severity → attempt_contact; if OK, engaged; if failed,
   escalated_to_case.
4. critical severity → immediate compliance.case row + case_id linked.
5. assess_engagement re-runs at followup_due_at; closes if engaged,
   escalates otherwise.
6. Every state transition writes to `audit.event_log`.

## Invariants

- I1. `governor` graph unchanged in topology; only its effect-emission
  side adds a new event channel.
- I2. `compliance.case` rows produced by interventions are flagged
  `case_type='welfare'` (distinguishable from manual cases).
- I3. The workflow is idempotent on `signal_id` — running twice for
  the same signal does not produce two interventions.

## New tests

`tests/test_intervention_workflow.py` — one test per severity branch +
the followup pause+resume cycle (LangGraph checkpointer mock).

## Rollback

- New schema: `DROP TABLE rg.intervention`.
- New workflow: delete the package.
- Governor edit: revert the single-line event emission.

## Risks

- **R1.** Contact-attempt logic is operator-dependent (email vs SMS vs
  in-app). The graph emits a `CONTACT_REQUESTED` event; the actual
  channel is the operator's responsibility.
- **R2.** Pause+resume via checkpointer requires Postgres checkpointer
  to be wired (currently NotImplemented). Blocked-by: checkpointer
  wiring is a prerequisite for P1-9 in production.
