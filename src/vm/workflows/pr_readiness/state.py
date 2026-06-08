"""Typed state for the PR-readiness self-engineering loop.

Three graphs share this shape (the methodology, ADR pending):

    Phase 1  plan graph     — run every deliverable's idempotent apply()
    Phase 2  gap graph      — run every deliverable's check() vs the live
                              system; score fidelity; emit the gap list
    Phase 3  alter          — feed gaps back into the DELIVERABLES manifest
                              (manifest.py); re-running rebuilds the graph

Why LangGraph: every node is a pure, replayable state→state function, so the
plan is idempotent (re-run = no-op where already satisfied) and the framework
forces the engineering invariants — typed state, deterministic merge, audit
emission per node — onto the *plan itself*, not just the product.
"""

from __future__ import annotations

from operator import add
from typing import Annotated, Any, TypedDict


def _merge(a: dict | None, b: dict | None) -> dict:
    """Deterministic dict reducer — later node wins on key collision.

    Lets independent deliverable nodes each contribute their own slice of
    `results` without a barrier, the same posture the governor graph uses
    for its per-node state slices.
    """
    return {**(a or {}), **(b or {})}


class PRReadinessState(TypedDict, total=False):
    # ── Input ──────────────────────────────────────────────────────────
    goal: str
    """One-line statement of the real goal the plan is measured against."""

    # ── Per-deliverable outcomes ───────────────────────────────────────
    results: Annotated[dict[str, dict[str, Any]], _merge]
    """deliverable_id -> {status, kind, evidence}. status ∈
    {already_satisfied, completed, proposed, blocked_external,
     blocked_legal, blocked_on_deps}."""

    audit_trail: Annotated[list[dict[str, Any]], add]
    """Append-only node-by-node trail (mirrors audit.event_log discipline)."""

    # ── Phase 2 output ─────────────────────────────────────────────────
    fidelity: float
    """satisfied_weight / total_weight ∈ [0,1] — distance to the goal."""

    gaps: list[dict[str, Any]]
    """Unsatisfied deliverables, severity-ranked, each with a fill hint.
    This list is the Phase-3 input."""
