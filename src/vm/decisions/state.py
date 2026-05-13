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


class DecideState(TypedDict, total=False):
    """State for the LIVE-mode decision graph (ADR-015 — the actual
    auth-time decisioning path, not the post-hoc replay).

    The graph mirrors what `Evaluator.decide()` does today in flat
    Python, but every step is its own node with typed input/output —
    so the trust-contract clauses (artifact versioning, deterministic
    nodes, audit-tx atomicity) bind on the decision itself, not just
    on the replay.

    `simulate=True` short-circuits the commit node: the same decision
    is computed but no row is written to `credit.limit_event` or
    `audit.event_log`. Used by `POST /v1/decisions/{event_id}/simulate`
    (analyst dry-run) and by the shadow-test path in the i2c webhook.
    """

    # ── Input ──────────────────────────────────────────────────────────
    person_id: str
    """UUID; routes the per-person DB pull (`credit.facility`)."""

    facility_id: str | None
    """If known by the caller, skip the facility lookup. Otherwise
    `load_facility` picks the most-recent active facility for the
    person."""

    event_ctx: dict[str, Any]
    """Free-form context the rules engine can reference — for the i2c
    hot path this carries `{'drawdown': {'amount': <decimal>}}` so
    the affordability/exposure rules have something to compare against."""

    jurisdiction: str
    """ISO-ish jurisdiction code — narrows which :Rules apply.
    Defaults to 'US-NJ' for the RT pilot but every Rule is filtered
    by `jurisdiction_scope` independent of this — that's belt + braces."""

    actor_id: str
    """Whoever caused the decision to run. For i2c traffic this is
    `i2c:<binding_id>`; for `simulate` it is `simulate:<analyst_id>`."""

    simulate: bool
    """When True, the `commit_decision` node is a no-op. Default False."""

    # ── Pulls ──────────────────────────────────────────────────────────
    facility: dict[str, Any]
    """The `credit.facility` row read from the per-person DB."""

    feature_snapshot: dict[str, Any]
    """The values the rules engine bound against. Captured at
    decision time so the replay (REPLAY-mode graph) can rehydrate
    them byte-identically."""

    applicable_rules: list[dict[str, Any]]
    """The subset of :Rule nodes that survive jurisdiction-scope +
    status filtering. The list defines the compilation artifact."""

    # ── Evaluation ─────────────────────────────────────────────────────
    tier1_firings: list[dict[str, Any]]
    """Hard-limit Rule firings (tier=1). Always rank-ordered."""

    tier2_firings: list[dict[str, Any]]
    """Declarative Rule firings (tier=2). Rank-ordered by effect-
    restrictiveness, then by priority, then by id (lex)."""

    shadow_firings: list[dict[str, Any]]
    """Rules in status='shadow' that would have fired but don't
    affect the decision. Land in `credit.rule_shadow_log` on commit."""

    winning_rule: dict[str, Any]
    """Rank-0 firing across tier-1 + tier-2 (Tier 1 wins ties).
    Empty dict when no rule fired ⇒ clean AUTHORISE branch."""

    # ── Compilation artifact ──────────────────────────────────────────
    rule_versions_hash: str
    """sha256 over (rule_id, rule_version) for `applicable_rules`,
    in canonical order. Mirrors the column on `credit.limit_event`.
    Computed once per graph invocation; replay loads the same
    artifact identified by this hash."""

    compiled_artifact_id: str
    """The artifact lookup key — opaque uuid string. Replay matches
    on this to load the exact compiled rule set; without it,
    explain falls back to 'best-effort, version unknown' mode."""

    # ── Commit + response ──────────────────────────────────────────────
    limit_event_id: str | None
    """`credit.limit_event.event_id` of the row this decision
    materialised. `None` on a clean AUTHORISE (no row written) OR
    on `simulate=True` (no row should be written)."""

    decision: str
    """One of `AUTHORISE | DECLINE | DECLINE_WITH_REASON`. The
    spec-pinned wording per VM brief §3 + ADR-016."""

    reason_code: str | None
    """Stable code surfaced to the operator. Always set on
    DECLINE/DECLINE_WITH_REASON; None on AUTHORISE."""

    # ── Differential check (shadow mode in i2c webhook) ────────────────
    legacy_decision: dict[str, Any]
    """Result of the flat-Python `Evaluator.decide()` run side-by-side
    against the same inputs. Used by the shadow-test step in the i2c
    webhook to catch divergences before flipping the hot path."""

    divergence: dict[str, Any]
    """Set when `legacy_decision != decision`. Shape:
        {
          'agreed': bool,
          'legacy_decision': str, 'legacy_reason': str | None,
          'live_decision':   str, 'live_reason':   str | None,
          'firing_diff':     list[str],  # rule ids that differ
        }
    Disagreement also writes a row to `audit.live_divergence`."""
