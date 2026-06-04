# Draft PR body — copy into the GitHub UI

**PR URL to create:** https://github.com/travisedwarddayton-ui/responsible-technology/pull/new/gap-closure/scaffold

**Title:** `feat(remediation): gap-closure scaffold + 17 specs + 3 applied`

**Body:**

---

## Summary

Lands the **remediation LangGraph scaffold** plus **17 engineering specs** (6 P0, 6 P1, 5 P2) and **3 P0 items applied to the working tree**. All applies were driven through the graph in apply-mode against pre-drafted specs (per the project's `no_api_self_calls` rule — specs are INPUT, not LLM-drafted-from-a-node).

### Validation surface (109 mapped items across 3 sources)

- **Patent US 12,573,261 B2** — Claim 1 from the USPTO gazette + Claims 2-10 from Google Patents (just landed via P0-6). Two independent claims (1 + 7), eight dependents.
- **Data Architecture Specification** — 78 SpecRequirements from `_v1_spec_requirements.yaml`.
- **WagerTrust commercial site** — 13 capability claims.

### Coverage progression

```
Baseline:         66 ✅ / 15 🟡 / 21 ❌ / 7 🅳   (60%)
After P0 (full):  74 / 14 / 14 / 7              (68%)
After P1 (full):  80 / 14 / 8  / 7              (73%)
After P2 (human): 80 / 14 / 8  / 7  + 6 routed to human review
```

### Commits in this PR

```
10c8d2d  feat(remediation): apply P0-6 (retrieve Claims 2-10)
641c357  feat(remediation): draft 5 P2 engineering specs
b7d2da1  feat(remediation): apply P0-4 (ref.operator_contracts)
63a0983  feat(remediation): draft 6 P1 engineering specs
994f8dd  feat(remediation): apply P0-2 (spec doc-drift)
b2c4afb  feat(remediation): graph + 6 P0 specs + 8 tests + gap analysis
```

## What's in the graph

`src/vm/workflows/remediation/` — 25-node topology matching `docs/remediation-langgraph-design.md`:

- 5-way routing on `item_type`: `mechanical_edit` / `code_proposal` (Qwen) / `doc_edit` / `schema_migration` / `human_review`
- Per-item refine loop (≤3 iterations → quarantine)
- Tier loop (P0 → P1 → P2)
- All audit events flow through `audit.event_log` via the existing hash chain

**Dry-run mode** (default) produces verify-plans without working-tree writes. **Apply mode** (`dry_run=False`) executes the spec's diff blocks / SQL / human-queue append.

## What's applied to the working tree (3 of 6 P0)

| Spec | What it did | Files touched |
|---|---|---|
| **P0-2** | 4 yaml edits closing the doc-drift partials | `_v1_spec_requirements.yaml` (SQ6 decided, P1 reword, PL2 notes, §7 header) |
| **P0-4** | New `ref.operator_contracts` table | `scripts/migrations/010_p0-4.sql`, `src/vm/db/schema.sql`, spec yaml |
| **P0-6** | Retrieved Claims 2-10 from Google Patents; updated coverage | `docs/us-12573261-b2.md`, `docs/gap-analysis.md` |

## What's still in dry-run only

3 P0 items + 6 P1 items + 5 P2 items. The 5 P2s are routed to `human_review_node` by design (broker selection, AWS hosting, warehouse, multi-region, SOC 2 — none should be autonomously executed). The 3 remaining P0s + 6 P1s have full specs in `docs/remediation/specs/`, ready to apply.

## Tests

```
tests/test_remediation_*.py — 36 host-side assertions, 0.06s, no DB:
  load_gap_analysis · classify · topological_sort · idempotent
  quarantine_on_max_iters · infra_never_applied · audit_chain_intact · dry_run
```

All passing.

## Test plan

- [ ] Review the 6 P0 + 6 P1 + 5 P2 specs in `docs/remediation/specs/` for architect-quality
- [ ] Confirm the design doc topology (`docs/remediation-langgraph-design.md`) matches what's implemented
- [ ] Review the gap analysis (`docs/gap-analysis.md`) for the 109-item cross-walk
- [ ] Verify YAML round-trip: `python3 -c "import yaml; yaml.safe_load(open('ontology/spec-requirements/_v1_spec_requirements.yaml'))"`
- [ ] Run host-side remediation tests: `PYTHONPATH=src python3 -m pytest tests/test_remediation_*.py --noconftest`
- [ ] Run the dry-run: `PYTHONPATH=src python3 scripts/run_remediation_dry_run.py`
- [ ] Review the dry-run report: `docs/remediation/dry-run-p0-report.md`
- [ ] Make merge / apply-next-item / additional-changes decisions

## Known follow-ups (called out in the specs)

1. **Plumbing PR (next):** wire `langgraph` dep + Postgres checkpointer + `open_pr_for_tier` body
2. **Remaining P0 applies:** P0-1 (patent waterfall — needs Qwen at `deathstar:8000`), P0-3 (marketing copy, human review by design), P0-5 (exclusivity flag)
3. **YAML-append block parsing** in `apply.py` so specs like P0-2's "append a notes block" pattern can be fully driven by the graph rather than the partial-via-manual-tail-edit we did for P0-2

🤖 Generated with [Claude Code](https://claude.com/claude-code)
