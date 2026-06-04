# Remediation LangGraph — design (for approval)

**Status:** design, NOT shipped. No code or schema mutations have been made.
**Purpose:** a single comprehensive LangGraph that drives the gap-closure work catalogued in `docs/gap-analysis.md`. The graph is the **work-distribution + verification engine**; the actual diffs come from a mix of mechanical edits, Qwen-drafted code-change proposals, and (for infra) human review tasks.
**Pattern:** Claude-as-architect + Qwen-as-developer (project pattern), with hard invariants and bounded refine loops.

---

## 1. Why a LangGraph (not a script)

A script could iterate `for gap in gaps: do_thing(gap)` — but the gap-analysis surfaces five classes of work (mechanical edit, code proposal, doc edit, schema migration, infra change) with three different convergence postures (immediate / refine-loop / human-review), cross-gap dependencies (M-1 unblocks P-4/P-5/M-3), and a strict requirement that no change ships without a verify gate. That is a workflow with state, branches, gates, and resumability — which is exactly what LangGraph was built for. The existing 12 in-repo graphs already use this pattern (governor, agent, qa_framework), so this is the project's native shape.

This graph also embodies project memory: **mechanical edits for surgical work, Qwen `code_change_proposal` for substantive new logic, never post-process destructively, idempotent + convergent + resumable by default.**

---

## 2. Topology (single graph)

```
                              START
                                ↓
                       load_gap_analysis
                                ↓
                      extract_work_items
                                ↓
                      classify_work_items
                                ↓
                       prioritize_queue
                                ↓
                  ┌─────────────────────────────┐
                  │       tier_dispatcher       │ ← loop entry point
                  └─────────────────────────────┘
                                ↓
                  fan_out_workers  (parallel within tier)
                                ↓
        ┌───────────────────────┴───────────────────────┐
        │           per-WorkItem subgraph                │
        │                                                │
        │     load_target_context                        │
        │              ↓                                 │
        │     draft_engineering_spec  (Claude/Opus)      │
        │              ↓                                 │
        │     route_by_type ──┬→ mechanical_edit_node    │
        │                     ├→ qwen_proposal_node      │
        │                     ├→ doc_edit_node           │
        │                     ├→ schema_migration_node   │
        │                     └→ human_review_node ──┐   │
        │                              ↓             │   │
        │                       apply_change         │   │
        │                              ↓             │   │
        │                          verify            │   │
        │                              ↓             │   │
        │                  gate_invariants           │   │
        │                  ┌───────┴────────┐        │   │
        │                pass               fail     │   │
        │                  ↓                 ↓       │   │
        │           record_success     refine_loop   │   │
        │                  ↓             (≤3 it)     │   │
        │             emit_audit          ↓          │   │
        │                  ↓        quarantine ──────┤   │
        │                  └──────────────┬──────────┘   │
        └───────────────────────────────┬─┴──────────────┘
                                        ↓
                              aggregate_results
                                        ↓
                             gate_tier_complete
                              ┌─────────┴─────────┐
                          all done?            still open?
                              ↓                     ↓
                       open_pr_for_tier   →   tier_dispatcher (next priority)
                              ↓
                          summarize
                              ↓
                              END
```

Three loops:
1. **per-item refine loop** (≤3 iterations) inside the per-WorkItem subgraph.
2. **tier loop** (P0 → P1 → P2) at the `gate_tier_complete` conditional edge.
3. **fan-out within a tier** for parallel WorkItem execution.

---

## 3. State shape (`RemediationState`)

```python
class WorkItem(TypedDict):
    id: str                          # stable: sha256(gap_section + affected_files[0])
    gap_section: str                 # e.g. "M-1", "OC-1", "Patent Claim 1 (d-g)"
    priority: Literal["P0", "P1", "P2"]
    item_type: Literal["mechanical_edit","code_proposal","doc_edit",
                       "schema_migration","infra_change"]
    affected_files: list[str]
    affected_tests: list[str]
    spec_md: str                     # engineering spec from draft_engineering_spec
    acceptance_criteria: list[str]
    invariants: list[str]
    blocked_by: list[str]            # other WorkItem.id
    status: Literal["pending","in_progress","done","quarantined","blocked"]
    attempts: int
    history: list[str]               # per-attempt notes
    content_hash: str | None         # of the applied diff (idempotency anchor)

class RemediationState(TypedDict):
    gap_analysis_path: str           # docs/gap-analysis.md
    gap_analysis_sha: str            # checksum; re-derives if changed
    work_items: list[WorkItem]
    current_tier: Literal["P0","P1","P2"]
    completed_ids: list[str]
    quarantined_ids: list[str]
    audit_events: list[dict]         # appended at every node
    max_iters_per_item: int          # default 3
    dry_run: bool                    # if True, draft + verify-plan only; no apply
    branch_name: str                 # gap-closure/<tier>-<run_id>
    pr_url: str | None
    error: str | None
```

State is the contract. A LangGraph Postgres checkpointer makes every node transition durable — resume from any checkpoint by `thread_id`.

---

## 4. Nodes (purpose / contract)

Each node follows the project's nine-section convention from `patent-workflow-engineering.md` in abbreviated form.

### 4.1 `load_gap_analysis`
- **Purpose.** Parse `docs/gap-analysis.md`; extract sections {M-1…, P-1…, OC-1…, SO-1…, Patent §1 steps, roadmap rows}.
- **I/O.** Reads the file; writes `state.work_items` (raw) + `state.gap_analysis_sha`.
- **Idempotency.** If `state.gap_analysis_sha` matches input, skip.
- **Failure.** Missing file → fail-closed; corrupt markdown → quarantine all items, surface to human.

### 4.2 `extract_work_items`
- **Purpose.** Hydrate raw sections into `WorkItem`s.
- **Logic.** For each gap: heuristic infer `item_type`, `affected_files` (regex over cited paths), `affected_tests` (glob `tests/test_<related>.py`), `blocked_by` (cross-references in markdown), `priority` (from roadmap section).
- **Output.** Typed `WorkItem` list. Unclassifiable items get `item_type="infra_change"` (safest default — routes to human).

### 4.3 `classify_work_items`
- **Purpose.** Validate classifications. Re-grade ambiguous items by inspecting target files (LOC count, file extension, presence of migrations dir).
- **Heuristics.**
  - `.md` only → `doc_edit`
  - `schema.sql` or `migrations/*` → `schema_migration`
  - `.py` with ≤ 50 LOC change estimate → `mechanical_edit`
  - `.py` with > 50 LOC or new file → `code_proposal`
  - AWS / Terraform / Dockerfile / CI → `infra_change`
- **Exit invariant.** Every item has a non-null `item_type` and `priority`.

### 4.4 `prioritize_queue`
- **Purpose.** Topological sort on `blocked_by`; compute waves per tier.
- **Output.** `state.current_tier="P0"` initially; queue ordered.

### 4.5 `tier_dispatcher`
- **Purpose.** Loop entry point. Selects the next tier with open items.
- **Exit.** All tiers done → → `summarize`. Otherwise → `fan_out_workers`.

### 4.6 `fan_out_workers`
- **Purpose.** Spawn one branch per pending WorkItem in `current_tier`.
- **Concurrency.** LangGraph send-API fan-out. Items lock by `id` (advisory in checkpoint) so re-runs don't double-apply.

### 4.7 `load_target_context` *(per item)*
- **Purpose.** Read affected files at HEAD; collect test files; build a token-bounded context window for the architect node.
- **Budget.** 30 KB context cap per item; if exceeded, summarise via Claude Haiku first.

### 4.8 `draft_engineering_spec` *(per item, Claude Opus)*
- **Purpose.** Produce an engineering spec at code-level detail. Per memory: **engineering plan depth before Qwen**.
- **Output (`spec_md`).** Always contains:
  1. The change-list with file:line anchors.
  2. `acceptance_criteria[]` — what must be true post-change.
  3. `invariants[]` — what must remain true (e.g. "audit chain still verifies", "no test currently green turns red").
  4. The new/modified tests with their assertions written out.
  5. Rollback plan.
- **Failure.** If the architect cannot produce all five → quarantine (don't pass undercooked specs to Qwen — memory: undercooked plans cause Qwen hallucination).

### 4.9 `route_by_type` *(per item, conditional edge)*
- **Purpose.** Branch on `item_type`.
- **Edges:** `mechanical_edit` | `qwen_proposal` | `doc_edit` | `schema_migration` | `human_review`.

### 4.10 `mechanical_edit_node`
- **Purpose.** Apply exact find/replace using project `mechanical_text_edit`. Surgical changes only (per memory).
- **Failure modes.** Pattern not found → quarantine immediately, no retry (mechanical edits never retry creatively).

### 4.11 `qwen_proposal_node`
- **Purpose.** Call Qwen3-Coder-30B-AWQ at `deathstar:8000` with the engineering spec + target context. Receive a `code_change_proposal`. Apply via project tooling. **Never post-process destructively** (per memory).
- **Budget.** 8K output tokens per item.

### 4.12 `doc_edit_node`
- **Purpose.** Edits to `docs/*.md`. Typically mechanical, but tolerates Claude-drafted prose when prose is the deliverable (e.g. spec rewording).

### 4.13 `schema_migration_node`
- **Purpose.** Write a new migration in `scripts/migrations/`; update `_ddl_apply.py` keeping it idempotent; add a `test_migration_drift.py`-style assertion.
- **Invariant.** Migration must be re-runnable (`IF NOT EXISTS`, `DROP TYPE IF EXISTS`, etc.).

### 4.14 `human_review_node`
- **Purpose.** For `item_type=="infra_change"`. **No autonomous infra mutations.** Emits a task to `docs/human-review-queue.md` with full context, then marks the item `blocked` and returns without applying.
- **Rationale.** AWS, CI, hosting topology, broker selection — these have shared-state blast radius (per memory: never destructive on shared data; carefully consider reversibility).

### 4.15 `apply_change`
- **Purpose.** The atomic write site. All `*_node`s above prepare a `pending_diff`; `apply_change` is the single point that writes to the working tree.
- **Atomicity.** Stage + write + verify-write-back. On exception → revert + flag `error`.

### 4.16 `verify`
- **Purpose.** Multi-stage gate. Runs in order, short-circuits on first failure:
  1. `ruff check` (or project linter).
  2. `mypy` / type check on touched modules.
  3. Affected `pytest` paths (`affected_tests` + tests covering touched modules).
  4. **Invariant assertions** from the spec (e.g. "audit chain verifies", "decide.evaluate is byte-equal for an unchanged corpus" — per `test_decision_corpus_invariant.py`).
- **Output.** `verify_report` block attached to the item.

### 4.17 `gate_invariants` *(conditional edge)*
- **Edges:** `pass → record_success`; `fail → refine_loop` (if `attempts < max_iters`); `exhausted → quarantine`.

### 4.18 `refine_loop`
- **Purpose.** Claude reads `verify_report` failure → drafts a delta patch → returns to `apply_change`.
- **Convergence.** Hard cap `max_iters_per_item=3`. After cap → `quarantine`.

### 4.19 `record_success`
- **Purpose.** Mark item `done`. Compute `content_hash` of the applied diff. Append to `state.completed_ids`.

### 4.20 `emit_audit`
- **Purpose.** Append an event to `state.audit_events` AND to `audit.event_log` via the existing `vm.audit.hash_chain.append_event` — so this graph's actions land in the same hash-chained log as production decisions. This is a deliberate choice: the remediation work IS auditable governance work.

### 4.21 `quarantine`
- **Purpose.** Append item to `state.quarantined_ids`, write a triage block to `docs/remediation-quarantine.md` with: spec, verify_report, last attempt's diff, suggested next steps.

### 4.22 `aggregate_results`
- **Purpose.** Compute coverage delta against `docs/gap-analysis.md`. How many items closed, partial, quarantined per tier.

### 4.23 `gate_tier_complete` *(conditional edge)*
- **Edges:** `tier_done & next_tier_exists → open_pr_for_tier`; `tier_done & no_next → summarize`; `items_still_open → fan_out_workers` (re-enter same tier).

### 4.24 `open_pr_for_tier`
- **Purpose.** Atomically commit all `done` items in this tier on `state.branch_name`, push, open a PR with the per-item audit chain in the body. **Stops before merging** — humans merge.

### 4.25 `summarize`
- **Purpose.** Produce a final report: items closed / quarantined, coverage delta, test additions count, PR URLs.

---

## 5. Conditional edges & gates — explicit

| Edge | From | To | Condition |
|---|---|---|---|
| C1 | `route_by_type` | `mechanical_edit_node` | `item.item_type == "mechanical_edit"` |
| C2 | `route_by_type` | `qwen_proposal_node` | `item.item_type == "code_proposal"` |
| C3 | `route_by_type` | `doc_edit_node` | `item.item_type == "doc_edit"` |
| C4 | `route_by_type` | `schema_migration_node` | `item.item_type == "schema_migration"` |
| C5 | `route_by_type` | `human_review_node` | `item.item_type == "infra_change"` |
| C6 | `gate_invariants` | `record_success` | `verify_report.passed` |
| C7 | `gate_invariants` | `refine_loop` | `not verify_report.passed and item.attempts < max_iters` |
| C8 | `gate_invariants` | `quarantine` | `not verify_report.passed and item.attempts >= max_iters` |
| C9 | `gate_tier_complete` | `fan_out_workers` | `any(item.status in {pending,in_progress} for item in current_tier_items)` |
| C10 | `gate_tier_complete` | `open_pr_for_tier` | `all(item.status in {done,quarantined,blocked} for item in current_tier_items) and exists(next_tier)` |
| C11 | `gate_tier_complete` | `summarize` | `all_done and not exists(next_tier)` |

---

## 6. Properties (the engineering substance)

### 6.1 Idempotency
- `state.gap_analysis_sha` keys WorkItem derivation. Re-running with the same input → identical WorkItems → already-done items skip (status check at `tier_dispatcher`).
- `mechanical_edit_node` writes are exact-match find/replace; second run is a no-op.
- `qwen_proposal_node` writes are deduped by `content_hash`; identical proposals don't re-apply.
- `schema_migration_node` migrations use `IF NOT EXISTS` patterns; second run no-ops.

### 6.2 Convergence
- Per-item bounded by `max_iters_per_item=3`. After 3 → quarantine.
- Per-tier bounded by the number of items × `max_iters`. After exhaustion → tier-PR with whatever closed + quarantine list.
- Per-graph bounded by 3 tiers × tier bound. No infinite loops.

### 6.3 Resumability
- LangGraph Postgres checkpointer (`langgraph.checkpoint.postgres.PostgresSaver` — same pattern as `agent/graph.py`).
- Resume from any node by `thread_id`. State carries `completed_ids` + `quarantined_ids` + per-item `attempts`/`history`.
- `tier_dispatcher` is the natural re-entry point.

### 6.4 Auditability
- Every node emits one event into `audit.event_log` via the existing hash chain.
- The PR body for each tier includes the chain segment.
- A regulator could replay the remediation work the same way they replay a credit decision.

### 6.5 Safety
- No autonomous infra mutations: `infra_change` routes to `human_review_node`.
- No destructive operations on shared data: writes are scoped to the working tree on a feature branch; nothing lands on `main` without human merge.
- No `--no-verify`, no force-push, no hook bypass. Per project memory.

### 6.6 Budgets
- Per-item Qwen budget: 8K output tokens.
- Per-item Claude (architect) budget: 4K output tokens for spec.
- Per-item refine budget: 3 iterations.
- Per-tier wall-clock budget: 30 min (configurable; soft cap, surfaces as warning).

---

## 7. Coverage check — does it close the gaps?

Cross-walk of the 17 items in `gap-analysis.md` §6 against the graph's routing:

| # | Gap | Tier | Routed to | Closable by graph? |
|---|---|---|---|---|
| 1 | Patent Claim 1 (d-g) waterfall in `/authorise` | P0 | `qwen_proposal_node` (substantive new logic in api.py:152-232; +new test for cash-credit waterfall) | ✅ |
| 2 | Spec edits (SQ6 closed, P1 rewording, PL2 NOTIFY canonical, §7 wording) | P0 | `doc_edit_node` | ✅ |
| 3 | Marketing copy fixes (OC-1/2/3) | P0 | `human_review_node` (lives on external website, out of repo scope) | ⚠️ acknowledged out of repo; graph emits the copy-fix recommendation to the queue |
| 4 | `ref.operator_contracts` table | P0 | `schema_migration_node` | ✅ |
| 5 | `rt_capital.exclusivity` seed + read | P0 | `schema_migration_node` (seed) + `mechanical_edit_node` (a4_validate_jurisdiction) | ✅ |
| 6 | Pull Claims 2-10 from Google Patents | P0 | `qwen_proposal_node` (WebFetch + extend `docs/us-12573261-b2.md`) | ✅ |
| 7 | S3 Object Lock daily merkle push | P1 | `qwen_proposal_node` (audit/merkle.py extension) + `human_review_node` (IAM/bucket creation) | ✅ split |
| 8 | DSR workflow LangGraph (new `workflows/dsr/`) | P1 | `qwen_proposal_node` | ✅ |
| 9 | Intervention workflow LangGraph (new `workflows/intervention/`) | P1 | `qwen_proposal_node` | ✅ |
| 10 | Generate Python+JS SDK from OpenAPI | P1 | `qwen_proposal_node` (CI integration + generator config) | ✅ |
| 11 | Cache invalidation (Dragonfly pubsub + bloom) | P1 | `qwen_proposal_node` | ✅ |
| 12 | RLS extension to wallet/activity/rg | P1 | `schema_migration_node` + `qwen_proposal_node` (purpose contexts) | ✅ |
| 13 | Eventing backbone (Redpanda/NATS/etc.) | P2 | `human_review_node` (broker selection) + `schema_migration_node` (outbox table) + `qwen_proposal_node` (emit code) once broker chosen | ✅ split |
| 14 | AWS hosting topology | P2 | `human_review_node` | ⚠️ out of autonomous scope by design |
| 15 | Analytical warehouse (SQ1 decision) | P2 | `human_review_node` | ⚠️ out of autonomous scope by design |
| 16 | Multi-region / data-residency | P2 | `human_review_node` | ⚠️ out of autonomous scope by design |
| 17 | SOC 2 Type II program | P2 | `human_review_node` (external program) | ⚠️ out of autonomous scope by design |

**Score:** 12 / 17 closable autonomously by this graph; 5 / 17 correctly routed to human review (4 infra + 1 marketing). No gap falls through unrouted. The graph's coverage on the *closable* surface is 100%; on the *full* gap analysis it is 71% by item count.

**Sub-gaps not in the §6 roadmap but flagged in §2.3 of gap-analysis (open SQs):** these are deliberately out of scope for the remediation graph because they are product decisions, not engineering gaps. Graph emits a note in `summarize` listing them as outstanding.

---

## 8. Test plan for the graph itself

| Test | What it asserts |
|---|---|
| `tests/test_remediation_load_gap_analysis.py` | Parses the current `gap-analysis.md` and produces ≥17 WorkItems with all priorities present. |
| `tests/test_remediation_classify.py` | Heuristic routing assigns correct `item_type` for each known gap. |
| `tests/test_remediation_topological_sort.py` | M-1 sorts before P-4 / P-5 / M-3 (its dependents). |
| `tests/test_remediation_idempotent.py` | Running the graph twice with same input on the same checkpoint thread → no double-application; second run is a no-op. |
| `tests/test_remediation_quarantine_on_max_iters.py` | After 3 failed refines, item is in `quarantined_ids` and a triage entry exists in `docs/remediation-quarantine.md`. |
| `tests/test_remediation_infra_never_applied.py` | `infra_change` items NEVER reach `apply_change`; they always exit via `human_review_node` with `status=blocked`. |
| `tests/test_remediation_audit_chain_intact.py` | Every successful `record_success` emits an `audit.event_log` row; chain re-verification passes. |
| `tests/test_remediation_dry_run.py` | With `dry_run=True`, no working-tree writes occur; specs and verify-plans are produced. |

---

## 9. Trade-offs considered

- **Per-item subgraph vs single flat graph.** Per-item subgraph (this design) is more readable and lets the refine loop be local. Trade-off: more nodes in the LangGraph object. Worth it.
- **Qwen for code vs Claude for code.** Qwen for substantive code (per memory: architect/developer split). Claude for engineering specs, prose, mechanical edits, and verify failure analysis. Avoids "API self-call" anti-pattern (Claude-API-from-a-node when Claude Code is already in the loop).
- **Single PR per tier vs per item.** Per tier: fewer PRs, easier to review thematically, atomic rollback at tier boundary. Trade-off: any one failing item blocks the rest of its tier from shipping. Mitigated by quarantine — quarantined items don't block PR open.
- **Run inside the existing `responsible-technology` repo vs a separate "ops" repo.** Inside this repo: the remediation graph IS part of the system being maintained, can use the same audit chain and Postgres checkpointer, dogfoods the platform. Decision: in-repo. Lives at `src/vm/workflows/remediation/`.
- **Refine cap of 3.** Higher caps invite slop; lower caps over-quarantine. 3 is the project's existing cap heuristic in other places.
- **Human-review queue file vs ticket system (Linear/Jira).** File first (`docs/human-review-queue.md`), can be wired to Linear later via webhook. Avoids new external dependency at this stage.
- **Stream-processor for eventing as autonomous vs human.** Broker selection is a load-bearing architectural decision with ops/cost implications — human-routed. Once broker is chosen, the outbox + emit code IS autonomous.

---

## 10. What I need from you before I build it

1. **Approve the topology** (§2 — single graph, 25 nodes, 3 nested loops) — yes / change / no.
2. **Approve the routing posture** (§7 table) — in particular: are you OK with the 5 items routed to `human_review_node`? Especially #14 AWS hosting and #13 broker selection — those are the most consequential and I'm explicitly NOT touching them.
3. **Approve dry-run-first** — first execution will be `dry_run=True` against P0 only, producing engineering specs and verify-plans without any working-tree writes, for your review before I unlock apply mode.
4. **Approve the in-repo location** `src/vm/workflows/remediation/` — vs. a separate sidecar.
5. **Approve writing remediation events into `audit.event_log`** — they ARE governance events; treating them as such means a regulator could see them. The alternative is a separate `meta.remediation_log` table.
6. **Confirm Qwen budget** — 8K output tokens per item is generous; happy to tune.
7. **Confirm refine cap = 3.**
8. **Anything you'd add / remove from the WorkItem state shape (§3).**

On approval I will (in order): scaffold `src/vm/workflows/remediation/`, write the state + node stubs + the 8 graph tests, wire the Postgres checkpointer, run the test suite, then execute `dry_run=True` against P0 and report back with the engineering specs for your review **before any apply.**
