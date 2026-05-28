"""Phase B QATarget — checks the existing Governor graph (the production
hot path per ADR-018 C18). The Decide graph is a parallel concern handled
separately if needed.

Per-node DB-touch expectations derived from direct source inspection of
`src/vm/governor/nodes/{loaders,regulators,effects}.py`. Each entry
records what the node's actual SQL reads/writes — not what prose docs
claim. The QA's job is precisely to surface drift between those.
"""

from __future__ import annotations

from vm.workflows.qa_framework.checks import UUID_PK_COLLISION_FREE
from vm.workflows.qa_framework.target import QATarget


def _descriptor():
    from vm.governor.graph import get_governor_graph
    from vm.governor.state import GovernorState
    from vm.workflows.qa_framework.descriptors import describe_compiled_graph
    return describe_compiled_graph(
        get_governor_graph(),
        state_fields=list(GovernorState.__annotations__.keys()),
    )


# Columns each loader actually SELECTs (audited from loaders.py).
PHASE_B_TARGET = QATarget(
    name="phase_b",
    descriptor_fn=_descriptor,

    db_expectations={
        # ── Reads ────────────────────────────────────────────────────────
        "load_person": [("identity", "person", (
            "person_id", "jurisdiction_code", "kyc_status", "kyc_tier",
            "kyc_expires_at", "pep_flag", "sanctions_flag",
            "self_excluded_until", "screening_pgsi_score",
            "screening_sogs_score", "safeguarding_alert",
            "self_disclosed_financial_concern", "date_of_birth",
        ))],
        "load_facility": [("credit", "facility", (
            "facility_id", "person_id", "current_limit", "available_credit",
            "outstanding_balance", "utilisation_pct", "affordability_score",
            "status", "currency", "originated_at",
        ))],
        # Patent §1(d-g) two-tier check reads C from cash_balance and X
        # from current_limit. No new tables — same credit.facility row.
        "two_tier_check": [("credit", "facility", (
            "facility_id", "cash_balance", "current_limit",
        ))],
        # NOTE: load_bindings reads from vm_platform DB via _platform_conn().
        # Our QA probes the main `vm` DB, so this will surface the same
        # ADR-017 split-DB finding Phase A flagged. Intentional — Phase B
        # should reproduce that signal.
        "load_bindings": [
            ("platform", "binding",  ("binding_id", "person_id", "operator_id",
                                       "operator_player_id", "per_operator_limit",
                                       "bound_at", "status")),
            ("platform", "operator", ("operator_id", "operator_name",
                                       "operator_type", "api_endpoint")),
        ],

        # ── Writes ───────────────────────────────────────────────────────
        "commit_effects": [
            ("credit", "limit_event", (
                "event_id", "facility_id", "previous_limit", "new_limit",
                "delta", "change_type", "trigger_source", "rule_id",
                "rule_version", "actor_id", "reason_code",
                "contributing_rules", "feature_snapshot", "effective_at",
                "rule_versions_hash", "compiled_artifact_id",
            )),
            ("credit", "facility", ("facility_id", "current_limit", "status")),
        ],
        # emit_audit_trail writes via append_event (audit.event_log) — the
        # audit_emission check verifies the call; the direct SQL is hidden
        # in the hash_chain primitive so db_dependency is NA for it.
    },

    # Phase B intentionally-not-implemented nodes:
    #   propagate is the Phase D ingest point — its docstring says
    #   "For C15 this is a no-op that records the PLANNED broadcast in
    #    state.broadcast_attempts so the state trace shows what WOULD
    #    happen. Phase D (C19) replaces this with real outbound HMAC-
    #    signed webhooks".
    intentionally_not_implemented=frozenset({
        "propagate",
    }),

    dedupe_neighbours={
        # commit_effects INSERTs into credit.limit_event with a fresh
        # uuid4() PK on every call — collision-by-construction impossible.
        # The UPDATE statements on credit.facility key on facility_id
        # which is also UUID-unique, so the per-update race protection
        # is the WHERE facility_id = %s itself.
        "commit_effects": UUID_PK_COLLISION_FREE,
    },

    node_prefix_to_module={
        # Exact node-name → module (no uniform prefix in Governor).
        "load_person":       "vm.governor.nodes.loaders",
        "load_facility":     "vm.governor.nodes.loaders",
        "load_rules":        "vm.governor.nodes.loaders",
        "load_features":     "vm.governor.nodes.loaders",
        "load_compliance":   "vm.governor.nodes.loaders",
        "load_bindings":     "vm.governor.nodes.loaders",
        "two_tier_check":    "vm.governor.nodes.two_tier",
        "compute_artifact":  "vm.governor.artifact",
        "regulate_tier1":    "vm.governor.nodes.regulators",
        "regulate_tier2":    "vm.governor.nodes.regulators",
        "resolve_outcome":   "vm.governor.nodes.regulators",
        "compute_effects":   "vm.governor.nodes.effects",
        "render_disclosure": "vm.governor.nodes.effects",
        "emit_audit_trail":  "vm.governor.nodes.effects",
        "commit_effects":    "vm.governor.nodes.effects",
        "propagate":         "vm.governor.nodes.effects",
    },

    db_schemas_to_probe=("identity", "platform", "audit", "credit", "compliance", "rg", "vault"),

    # Phase B's design: ONE terminal audit row + PostgresSaver checkpointer
    # for intermediate state. The audit_emission check verifies the
    # terminal node emits AND the graph has a checkpointer attached.
    audit_posture="terminal_with_checkpointer",
    terminal_audit_node="emit_audit_trail",
)
