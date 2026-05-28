"""Phase Underwriting QATarget."""

from __future__ import annotations

from vm.workflows.qa_framework.checks import UUID_PK_COLLISION_FREE
from vm.workflows.qa_framework.target import QATarget


def _descriptor():
    from vm.workflows.phase_underwriting.graph import get_phase_underwriting_graph
    from vm.workflows.phase_underwriting.state import UnderwritingState
    from vm.workflows.qa_framework.descriptors import describe_compiled_graph
    return describe_compiled_graph(
        get_phase_underwriting_graph(),
        state_fields=list(UnderwritingState.__annotations__.keys()),
    )


PHASE_UNDERWRITING_TARGET = QATarget(
    name="phase_underwriting",
    descriptor_fn=_descriptor,
    db_expectations={
        "u1_collect_inputs": [
            ("identity", "person", (
                "person_id", "date_of_birth", "credit_score",
                "annual_salary", "monthly_rent_or_mortgage",
                "monthly_food_expense", "monthly_health_expense",
            )),
        ],
        "u7_mint_or_update_facility": [
            ("credit", "facility", (
                "facility_id", "person_id", "status", "currency",
                "origination_limit", "current_limit", "available_credit",
                "outstanding_balance", "cash_balance", "originated_at",
                "last_reviewed_at",
            )),
        ],
        "u8_emit_initial_limit_event": [
            ("credit", "limit_event", (
                "event_id", "facility_id", "previous_limit", "new_limit",
                "delta", "change_type", "trigger_source", "rule_id",
                "rule_version", "actor_id", "reason_code",
                "contributing_rules", "feature_snapshot", "effective_at",
                "rule_versions_hash", "compiled_artifact_id",
            )),
        ],
    },
    intentionally_not_implemented=frozenset({"u3_fetch_external_credit"}),
    dedupe_neighbours={
        "u7_mint_or_update_facility":   UUID_PK_COLLISION_FREE,
        "u8_emit_initial_limit_event":  UUID_PK_COLLISION_FREE,
    },
    node_prefix_to_module={
        "u1_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u2_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u3_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u4_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u5_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u6_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u7_": "vm.workflows.phase_underwriting.nodes.underwrite",
        "u8_": "vm.workflows.phase_underwriting.nodes.underwrite",
    },
    db_schemas_to_probe=("identity", "platform", "audit", "credit"),
    audit_posture="per_node",
)
