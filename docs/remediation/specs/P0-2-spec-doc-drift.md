---
spec_id: P0-2
gap_section: "Documentation drift (SQ6, P1 wording, PL2 wording, §7 wording)"
priority: P0
item_type: doc_edit
affected_files:
  - ontology/spec-requirements/_v1_spec_requirements.yaml
affected_tests:
  - tests/test_ontology_concepts.py   # may need to update if it asserts SQ count by status
blocked_by: []
---

# P0-2 — Align spec text with as-built reality

## Problem

`_v1_spec_requirements.yaml` describes the system as it was originally envisioned. Implementation has since diverged in four explicit places. These are honest engineering choices; the spec just hasn't been updated. Each divergence currently shows as a 🟡 PARTIAL in the gap analysis purely because the words don't match.

## Change-list (file:line)

### Edit 1 — SQ6 status (l.787-791)

```diff
   - id: SQ6
     question: Audit log backing store — PostgreSQL with hash chain, or QLDB / immutable ledger DB?
-    spec_recommendation: undecided.
+    spec_recommendation: Postgres + per-row hash chain + daily merkle anchor in audit.daily_anchor (S3 Object Lock for off-site witness deferred to P-3).
     spec_section: "§9 (6)"
-    status: open
+    status: decided
+    decided_at: "2026-06-04"
+    implementation: src/vm/audit/hash_chain.py + src/vm/audit/merkle.py + audit.event_log + audit.daily_anchor
```

### Edit 2 — P1 (l.518-527) reword to per-(table, purpose)

```diff
   - id: P1
-    name: Lawful Basis Tagging
+    name: Lawful Basis Tagging (per-table-per-purpose)
     spec_section: "§6.1"
     description: >
-      Every column in every table carries metadata: lawful_basis (consent |
-      contract | legal_obligation | legitimate_interest), purpose,
-      retention_days, encryption_at_rest. Enforced through a data
-      catalogue (DataHub, Collibra) — code cannot create a column without
-      the tags.
+      Every (table, purpose) pair carries metadata: lawful_basis (consent |
+      contract | legal_obligation | legitimate_interests | vital_interests |
+      public_task), retention_days, dpia_required, statutory citation,
+      free-text notes. Stored in compliance.processing_basis (Postgres) and
+      authored in ontology/compliance/processing_basis.yaml. Lookup via
+      vm.compliance.basis.get_basis(table, purpose). Adding a (table,
+      purpose) without a basis raises at first read; tests/test_lawful_basis.py
+      enforces presence for the hot-path purposes. Per-column tagging via a
+      data-catalogue (DataHub/Collibra) is a future addition (P1++).
```

### Edit 3 — PL2 (l.846-859) note the NOTIFY substrate

Append a `notes:` block to PL2 describing the as-built NOTIFY substrate:

```yaml
    notes: >
      As implemented (2026-Q2), the warm-path stream uses PostgreSQL
      LISTEN/NOTIFY on channel 'vm_events' (see src/vm/features/projector.py)
      rather than Flink/Kafka-Streams. Functionally equivalent at single-node
      scale; horizontal scale-out requires introducing an eventing backbone
      (see roadmap P2 item: outbox + broker). Spec text retained for
      directional accuracy on the target architecture.
```

### Edit 4 — §7 header note (l.608-611)

Replace the bare comment with a substrate note before `event_topics:`:

```diff
 # ─────────────────────────────────────────────────────────────────────
-# §7  CANONICAL EVENT TOPICS (KAFKA)
+# §7  CANONICAL EVENT TOPICS (target: broker / current: LISTEN/NOTIFY + webhook)
 # ─────────────────────────────────────────────────────────────────────
+#
+# As of 2026-Q2 the system emits events via:
+#   (1) PostgreSQL LISTEN/NOTIFY 'vm_events' (intra-cluster, consumed by
+#       the feature projector and any future internal subscribers); AND
+#   (2) HTTP webhook fan-out from workflows/phase_d for the four
+#       operator-facing events (limit_changed, self_excluded,
+#       binding_revoked, denylist_changed).
+#
+# The named topics below describe the target broker surface. Migration
+# from NOTIFY+webhooks → broker is roadmap item P2-13 (outbox + Redpanda
+# or NATS, broker selection routed to human review).
```

## Acceptance criteria

1. `_v1_spec_requirements.yaml` parses as valid YAML after edits.
2. SQ6 `status` is `decided`.
3. P1 description references `compliance.processing_basis` and `ontology/compliance/processing_basis.yaml`.
4. PL2 carries a `notes:` block describing NOTIFY.
5. §7 section comment names both the NOTIFY substrate and webhook substrate.
6. `gap-analysis.md` coverage matrix can be re-computed and three of the four 🟡 partials in this set move to ✅.

## Invariants

- I1. No `:SpecRequirement` node IDs change. Downstream Cypher queries that count requirements by id are stable.
- I2. `tests/test_ontology_concepts.py` still passes (it validates concept↔table mappings, not spec requirement statuses).
- I3. The YAML structure (top-level keys: `domains`, `tables`, `principles`, `api_endpoints`, `event_topics`, `build_stages`, `open_decisions`, `capabilities`, `plumbing`, `portability_mechanisms`) is unchanged.

## New tests

None. This is documentation, not code. (Optional follow-up: a CI check that fails if any `open_decisions[].status == 'open'` for items where an ADR has actually closed them — useful gear for future drift detection, but not P0.)

## Rollback

`git revert` on this single commit. YAML is human-readable; no migration.

## Risks

- **R1.** A consumer of `:SpecRequirement` nodes that filters on `status=open` will see SQ6 disappear from their dashboard. Acceptable — that's the point.
- **R2.** P1 reword changes the verbal target of the principle. Anyone reading historical artefacts will see the change. Mitigation: keep the original phrasing in `notes:` as a historical record.
