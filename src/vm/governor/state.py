"""GovernorState — the typed wire format that every node reads and
incrementally writes (ADR-018).

The state has four logical regions:

  · INPUT       — set by the entry adapter; never rewritten downstream.
  · LOADED      — populated by loader nodes (load_person, load_facility,
                   load_features, load_rules, load_compliance, load_bindings).
  · REGULATED   — populated by regulator nodes (regulate_tier1/2 + resolve).
  · EFFECTS     — populated by effect nodes (compute/render/audit/commit/
                   propagate). The exit adapter projects from these.

Each node updates only the fields it touches; `total=False` enables
partial-state merging via LangGraph's state-update semantics. This
immutability-after-write property is what makes the graph trace a
valid replay artifact: a regulator querying any decision can reconstruct
the same state at every node boundary.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict


# The entry types tell the governor which trigger invoked it. The
# regulatory core is identical across triggers; entry + exit nodes
# branch on this discriminator.
EntryType = Literal[
    "decision",      # POST /webhooks/i2c/decision (synchronous auth)
    "posted",        # POST /webhooks/i2c/transaction-posted (close-the-loop)
    "simulate",      # POST /v1/decisions/simulate (analyst dry-run)
    "reuw",          # continuous re-underwrite (threshold-crossing, scoped)
    "operator",      # operator-initiated revoke/increase (scoped)
]

# Dry-run mode is orthogonal to entry type — a `decision` entry MAY
# be dry-run (governor used for what-if analysis without commits) and
# a `simulate` entry IS always dry-run.
EffectMode = Literal["live", "dry-run"]


class GovernorState(TypedDict, total=False):
    """The state-of-the-decision as the graph walks it."""

    # ── INPUT (set by entry adapter; immutable after) ──────────────────
    entry_type: EntryType
    """Which trigger invoked the governor. Drives entry/exit routing."""

    effect_mode: EffectMode
    """`dry-run` short-circuits commit_effects + propagate. Default `live`."""

    person_id: str
    """UUID; routes the per-person DB scope."""

    actor_id: str
    """`i2c:<binding_id>` | `simulate:<analyst_id>` | etc. Audited."""

    event_ctx: dict[str, Any]
    """Free-form context the rules engine reads. For decision/posted entries
    this carries `{'drawdown': {'amount': <decimal>}}`; for re-uw it
    carries the threshold-crossing payload."""

    jurisdiction_override: str | None
    """If set, regulate_* respects this instead of the loaded person's
    jurisdiction. Used by simulate entries for what-if-in-other-state."""

    # ── LOADED (populated by loader nodes; one node per region) ────────
    person: dict[str, Any]
    """`identity.person` row + computed `age`, KYC/PEP/sanctions flags."""

    facility: dict[str, Any]
    """`credit.facility` row — current_limit, available_credit, status."""

    features: dict[str, Any]
    """DragonflyDB feature snapshot, keyed by feature name."""

    rules: list[dict[str, Any]]
    """:Rule subgraph loaded for the active jurisdiction + statuses.
    Compiled to CompiledRule-equivalent dicts so the state is JSON-safe
    for the LangGraph checkpointer (which serialises the state)."""

    compliance: dict[str, Any]
    """Self-exclusion status, lawful_basis, affordability assessment.
    Distinct from `person` so a node touching only compliance doesn't
    have to claim it touched identity."""

    bindings: list[dict[str, Any]]
    """Every active (person, operator) binding. propagate iterates these
    for the cross-operator broadcast (C19)."""

    jurisdiction: str
    """Resolved jurisdiction for THIS decision. Either jurisdiction_override
    or person.jurisdiction_code."""

    # ── PATENT §1(d-g) two-tier arithmetic (populated by two_tier_check) ─
    two_tier_verdict: str
    """'cash_only' | 'cash_plus_credit' | 'insufficient'."""

    two_tier_new_cash: str | None
    """C after the transaction per the patent's §1(e/g) arithmetic, or
    None when verdict='insufficient'. String for Decimal serialisation."""

    two_tier_new_credit: str | None
    """X after the transaction per the patent's §1(g) arithmetic (C+X-S),
    or None when verdict='insufficient'."""

    # ── REGULATED (populated by regulator nodes) ───────────────────────
    tier1_firings: list[dict[str, Any]]
    """Hard-limit rule firings (tier=1)."""

    tier2_firings: list[dict[str, Any]]
    """Declarative rule firings (tier=2)."""

    shadow_firings: list[dict[str, Any]]
    """Rules in status='shadow' that would have fired but don't
    affect the outcome. Persisted to credit.rule_shadow_log."""

    winning_rule: dict[str, Any]
    """Rank-0 firing across tier1 + tier2 (tier1 wins ties).
    Empty dict when no rule fired ⇒ clean AUTHORISE branch."""

    decision: str
    """One of `AUTHORISE | DECLINE | DECLINE_WITH_REASON`. The
    spec-pinned wording per VM brief §3 + ADR-016."""

    reason_code: str | None
    """Stable code surfaced to the operator. Always set on
    DECLINE / DECLINE_WITH_REASON; None on AUTHORISE."""

    # ── ARTIFACT (compile-time pin) ────────────────────────────────────
    compiled_artifact_id: str
    """Content-addressed id over (rule_versions_hash + feature_catalog_hash
    + governor_handler_version + schema_version). Stamped on every
    credit.limit_event written by commit_effects so the REPLAY graph
    can pin the exact regulator state."""

    rule_versions_hash: str
    """sha256 over (rule_id, version, status) — the rule-set component
    of compiled_artifact_id."""

    # ── EFFECTS (populated by effect nodes) ────────────────────────────
    effects_planned: list[dict[str, Any]]
    """compute_effects produces a list of typed effects:
        {kind: 'facility_mutation', delta: ..., new_status: ...}
        {kind: 'audit_event',       action: ..., payload: ...}
        {kind: 'drawdown_write',    drawdown_id: ..., amount: ...}
        {kind: 'broadcast',         target_binding_ids: [...], ...}
    commit_effects walks the list and materialises each; dry-run
    leaves the list populated but skips materialisation."""

    disclosure_text: str | None
    """Rendered ECOA Reg B adverse-action notice. Present on
    DECLINE / DECLINE_WITH_REASON; None otherwise."""

    audit_sequence_no: int | None
    """audit.event_log sequence_no of the row emit_audit_trail wrote.
    None when no audit row was needed (clean AUTHORISE / dry-run)."""

    limit_event_id: str | None
    """credit.limit_event.event_id when commit_effects wrote a row.
    None on clean AUTHORISE (no limit change) OR dry-run."""

    broadcast_attempts: list[dict[str, Any]]
    """propagate populates one entry per active binding:
        {binding_id, operator_id, webhook_url, attempt_at, result}
    Empty on dry-run or when no broadcast is required."""
