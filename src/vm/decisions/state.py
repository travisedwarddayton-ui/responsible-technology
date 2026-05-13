"""Typed state contracts for the decision LangGraphs (ADR-015).

These TypedDicts are the wire format between graph nodes — LangGraph's
`StateGraph[T]` reads the type and uses it for state merging. Keep them
total=False so partial-state mutations from individual nodes are valid;
each node updates only the fields it touches.

This file ships in commit 1 ahead of the graph builders so the rest of
the codebase (routers, tests, fixtures) has a stable shape to import
against. The builders themselves arrive in commit 2.
"""

from __future__ import annotations

from operator import add
from typing import Annotated, Any, TypedDict


class ExplainState(TypedDict, total=False):
    """State for `POST /v1/decisions/{event_id}/explain` (replay mode).

    Populated incrementally as the graph walks: row → audit chain →
    rule subgraph → notice. Every field is final-state once written —
    nodes downstream read it, none rewrite it. That immutability is
    what makes the checkpoint a valid replay artifact.
    """

    # ── Input ──────────────────────────────────────────────────────────
    event_id: str
    """The `credit.limit_event.event_id` we are explaining."""

    # ── Postgres pull ──────────────────────────────────────────────────
    limit_event: dict[str, Any]
    """The full `credit.limit_event` row, dict-coerced from psycopg."""

    audit_chain_segment: list[dict[str, Any]]
    """Every `audit.event_log` row scoped to this resource, oldest first,
    sequence_no preserved. Used to verify hash-chain integrity and to
    surface the timeline that led to + followed the decision."""

    chain_intact: bool
    """`verify_chain_integrity` gate. False ⇒ the explain endpoint
    refuses to render a notice; the response is HTTP 422 with break
    details. No 'best-effort' replay on a corrupted chain."""

    # ── FalkorDB pull (rule subgraph) ──────────────────────────────────
    winning_rule: dict[str, Any]
    """The `:Rule` node whose effect won the conflict-resolution sort
    (engine.py `_resolve_winner`). May be empty if no rule fired (clean
    AUTHORISE); the explain notice handles that case."""

    contributing_rules: list[dict[str, Any]]
    """Every `:Rule` that fired, in the order they appear in
    `limit_event.contributing_rules` (rank order from the original
    decision-time sort). Includes the winner."""

    reason_codes: list[dict[str, Any]]
    """`:ReasonCode` nodes reached via `CARRIES` from any contributing
    rule. ECOA-grade adverse-action text lives on these."""

    citations: list[dict[str, Any]]
    """`:Reference` nodes reached via `CITES`. The authority chain a
    regulator inspects: regulation text, paragraph, URL, retrieval date."""

    jurisdictions: list[dict[str, Any]]
    """`:Jurisdiction` nodes reached via `GOVERNED_BY`. Usually
    singleton for a given decision."""

    # ── Replay provenance ──────────────────────────────────────────────
    rule_versions_hash: str | None
    """The sha256 over (rule_id, rule_version) for every rule loaded
    into the compiled artifact at decision time. NULL on legacy rows;
    those replay as 'best-effort, version unknown'."""

    compiled_artifact_id: str | None
    """The cached compiled-artifact identifier the decision ran
    against. Replay loads THIS artifact, not the current one. NULL on
    legacy rows."""

    feature_snapshot: dict[str, Any]
    """The feature values as they were at decision time, rehydrated
    from `limit_event.feature_snapshot`. Frozen — the explain notice
    quotes these verbatim."""

    # ── Output ─────────────────────────────────────────────────────────
    notice: str
    """The rendered ECOA Reg B adverse-action notice (or the
    pass-through 'AUTHORISE' acknowledgement). Plain text, no
    template-engine placeholders left in."""

    differential: dict[str, Any]
    """Result of the live differential check against the legacy
    `vm.chat.tools.explain_decision`. Shape:
        {
          'agreed': bool,
          'legacy_notice': str,
          'diff': list[str]  # unified-diff lines if disagreement
        }
    Disagreement also writes a row to `audit.explain_divergence`."""
