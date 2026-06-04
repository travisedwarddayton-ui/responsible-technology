"""Remediation graph state.

Two TypedDicts:

  WorkItem        — one gap → one item, the unit the per-item subgraph
                    processes. ID stable across runs (sha256 of spec_id +
                    affected_files[0]) so re-runs are idempotent.

  RemediationState — top-level state carried through the graph; LangGraph
                    Postgres checkpointer persists every transition.

ItemType drives the 5-way conditional edge in route_by_type. ItemStatus
gates re-entry: pending|in_progress become candidates; done|quarantined|
blocked are skipped by tier_dispatcher.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

# ─────────────────────────────────────────────────────────────────────
# Type aliases — kept tight; if you add a new item_type, update
# route_by_type's conditional edge map AND the 5 routing nodes.
# ─────────────────────────────────────────────────────────────────────

ItemType = Literal[
    "mechanical_edit",   # exact find/replace
    "code_proposal",     # substantive new logic → Qwen3-Coder
    "doc_edit",          # markdown / yaml edits
    "schema_migration",  # new migration in scripts/migrations/
    "infra_change",      # AWS / CI / hosting → human_review_node
]

Priority = Literal["P0", "P1", "P2"]

ItemStatus = Literal[
    "pending",           # not started
    "in_progress",       # currently being applied
    "done",              # applied + verified
    "quarantined",       # max_iters reached without convergence
    "blocked",           # routed to human_review or blocked_by another item
]


class WorkItem(TypedDict, total=False):
    # ── Identity ─────────────────────────────────────────────────────
    id: str                          # stable: sha256(spec_id + first affected file)
    spec_id: str                     # P0-1, P0-2, …
    gap_section: str                 # human-readable: "Patent Claim 1 (d-g)"

    # ── Routing ─────────────────────────────────────────────────────
    priority: Priority
    item_type: ItemType

    # ── Target ──────────────────────────────────────────────────────
    affected_files: list[str]
    affected_tests: list[str]

    # ── Plan (loaded from docs/remediation/specs/<spec_id>-*.md) ────
    spec_path: str                   # path of the spec file
    spec_md: str                     # the spec body
    acceptance_criteria: list[str]   # numbered list from spec
    invariants: list[str]            # I1, I2, … from spec

    # ── Dependency / lifecycle ──────────────────────────────────────
    blocked_by: list[str]            # other WorkItem.id values
    status: ItemStatus
    attempts: int
    history: list[str]               # one entry per attempt
    content_hash: str | None         # of the applied diff; idempotency anchor

    # ── Outputs (populated by per-item subgraph) ────────────────────
    verify_plan: dict[str, Any] | None       # what verify WOULD run (dry-run)
    verify_report: dict[str, Any] | None     # what verify DID find (apply mode)
    quarantine_reason: str | None


class RemediationState(TypedDict, total=False):
    # ── Inputs ──────────────────────────────────────────────────────
    gap_analysis_path: str           # default docs/gap-analysis.md
    specs_dir: str                   # default docs/remediation/specs
    gap_analysis_sha: str            # input-checksum; re-derive iff changed

    # ── Mode flags ──────────────────────────────────────────────────
    dry_run: bool                    # True → no working-tree writes
    max_iters_per_item: int          # default 3

    # ── Queue ───────────────────────────────────────────────────────
    work_items: list[WorkItem]
    current_tier: Priority

    # ── Outcomes ────────────────────────────────────────────────────
    completed_ids: list[str]
    quarantined_ids: list[str]
    blocked_ids: list[str]

    # ── Audit + lifecycle ───────────────────────────────────────────
    audit_events: list[dict[str, Any]]   # one entry per node transition
    branch_name: str
    pr_url: str | None
    run_id: str
    error: str | None
