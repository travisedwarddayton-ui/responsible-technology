---
spec_id: P2-13
gap_section: "M-1: §7 canonical Kafka event topics (broker selection + outbox)"
priority: P2
item_type: infra_change
affected_files:
  - docs/decisions.md       # ADR for broker selection
  - src/vm/db/schema.sql    # outbox + topic_offsets tables
  - src/vm/eventing/        # NEW package
  - src/vm/governor/nodes/effects.py
  - src/vm/workflows/phase_d/nodes/common.py
affected_tests:
  - tests/test_outbox.py    # NEW
  - tests/test_event_topics.py   # NEW (golden topic set)
blocked_by: []
---

# P2-13 — Eventing backbone (outbox + broker for §7 topics)

## Problem

§7 specifies 18 canonical "Kafka" event topics. Implementation has zero:
events go through `LISTEN/NOTIFY 'vm_events'` (intra-cluster) and
operator-facing HTTP webhooks (`phase_d.fan_out_webhooks`). This caps
horizontal scale and blocks the spec from being literally true. 14 of
the 15 ❌ MISSING items in the gap analysis live in §7.

## Routing

`item_type: infra_change` — broker selection is an org decision with
ops, cost, and team-skill implications. The graph routes this to
`human_review_node` for the decision; the engineering work (outbox,
emitters, consumer interfaces) is scoped here so once the decision is
made, the implementation isn't a fresh design exercise.

## Broker selection (the human-review portion)

Three viable options, in decreasing operational complexity:

| Option | Pros | Cons | Cost/mo (est., AWS) |
|---|---|---|---|
| **Apache Kafka / MSK** | Spec literal; ecosystem; battle-tested at scale | Heaviest ops; high baseline cost; replication groups | $200–500 |
| **Redpanda** | Kafka-API-compatible (drop-in for spec); no Zookeeper; lighter | Smaller community; newer | $80–200 |
| **NATS JetStream** | Lightweight; multi-tenancy; subject-tree hierarchy maps cleanly to our 18 topics | Not Kafka API; clients differ | $40–100 |

**Recommendation for human reviewer:** Redpanda. Honors §7 spec text
("Kafka topics") via API compatibility while keeping ops + cost
proportionate to current scale.

## Engineering (once broker is chosen)

### Edit 1 — `src/vm/db/schema.sql` outbox

```sql
CREATE TABLE IF NOT EXISTS eventing.outbox (
  outbox_id        BIGSERIAL PRIMARY KEY,
  topic            TEXT NOT NULL,
  partition_key    TEXT NOT NULL,    -- usually person_id or binding_id
  payload          JSONB NOT NULL,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  published_at     TIMESTAMPTZ,      -- NULL until broker confirms
  attempts         INT NOT NULL DEFAULT 0,
  last_error       TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_unpublished
  ON eventing.outbox (created_at) WHERE published_at IS NULL;
```

### Edit 2 — new `src/vm/eventing/` package

- `emitter.py`: `emit(topic, partition_key, payload)` → INSERT into outbox
  in the SAME transaction as the write that triggered it.
- `relay.py`: background worker that reads unpublished outbox rows,
  publishes to broker, sets `published_at`. At-least-once semantics.
- `topics.py`: enum of the 18 canonical topic names (mirrors spec §7);
  prevents typos.

### Edit 3 — wire emit calls

After each spec-§7 trigger event:
- `governor.compute_effects` after limit_event INSERT → emit
  `credit.limit.changed`
- `phase_a` after person mint → emit `identity.person.verified`
- `phase_a` after operator+binding mint → emit `platform.binding.created`
- `phase_c.c2_drawdown_commit` → emit `credit.drawdown.posted` +
  `activity.bet.placed`
- `audit/hash_chain.append_event` → emit `audit.event.recorded`
- ... (10+ more, one per topic)

### Edit 4 — `docs/decisions.md`

ADR-020 — Broker choice + outbox pattern.

## Acceptance criteria

1. All 18 topics in `topics.py` enum match spec §7 names exactly.
2. Outbox INSERT happens in the SAME transaction as the source write
   (verified by INSERT-then-rollback test asserting no broker publish).
3. Relay worker publishes outbox rows within 100 ms p99 in steady state.
4. Same payload published twice (relay restart mid-flight) is handled
   by broker idempotency keys.
5. Existing `phase_d` HTTP webhook fan-out continues to work alongside
   the broker (operators choose their integration mode).

## Invariants

- I1. `audit.event_log` hash chain unchanged.
- I2. Existing tests pass.
- I3. Spec §7 names are the contract; no extra topics or renames
  without ADR.

## Tests

`tests/test_outbox.py`, `tests/test_event_topics.py`.

## Rollback

Single-commit revert of the wire-up + drop eventing schema.

## Risks

- **R1.** Outbox-pattern correctness is subtle; well-known publish-
  twice + at-least-once issues exist. Idempotency keys + consumer-side
  dedup are mandatory.
- **R2.** Broker outage causes outbox growth. Set max-age purge +
  alerting.
- **R3.** Cost grows with topic count + throughput; baseline at
  current scale fits the table above.
