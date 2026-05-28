"""Phase A QATarget — everything specific about checking the Phase A graph."""

from __future__ import annotations

from vm.workflows.qa_framework.target import QATarget


def _descriptor():
    """Lazy: importing the descriptor at module-load time would force
    the Phase A graph to compile during QA framework import."""
    from vm.workflows.phase_a.graph import get_phase_a_graph
    from vm.workflows.phase_a.state import PhaseAState
    from vm.workflows.qa_framework.descriptors import describe_compiled_graph
    return describe_compiled_graph(
        get_phase_a_graph(),
        state_fields=list(PhaseAState.__annotations__.keys()),
    )


PHASE_A_TARGET = QATarget(
    name="phase_a",
    descriptor_fn=_descriptor,
    db_expectations={
        "a1_dedupe_person":   [("identity", "person", ("person_id", "national_id_hash"))],
        "a1_mint_person":     [("identity", "person", (
            "person_id", "legal_first_name", "legal_last_name", "date_of_birth",
            "national_id_hash", "country_of_residence", "jurisdiction_code",
            "kyc_tier", "kyc_status", "kyc_verified_at", "kyc_expires_at",
            "lawful_basis",
            # Patent §1(b) financial fields added by migration 010
            "annual_salary", "monthly_rent_or_mortgage",
            "monthly_food_expense", "monthly_health_expense",
            # Patent §1(b) + §2 credit score added by migration 011
            "credit_score",
        ))],
        "a1_register_router": [("platform", "person_registry", ("person_id",))],
        "a3_mint_operator":   [("platform", "operator", (
            "operator_id", "operator_name", "operator_type",
            "jurisdiction_code", "status",
        ))],
        "a4_resolve_person":  [("identity", "person", ("person_id", "kyc_status"))],
        "a4_resolve_operator":[("platform", "operator", (
            "operator_id", "status", "jurisdiction_code",
        ))],
        "a4_dedupe_binding":  [("platform", "binding", (
            "binding_id", "operator_id", "operator_player_id",
        ))],
        "a4_mint_binding":    [("platform", "binding", (
            "binding_id", "person_id", "operator_id", "operator_player_id",
            "binding_token_hash", "scopes", "status",
        ))],
    },
    intentionally_not_implemented=frozenset({
        "a2_request_card", "a2_await_provisioned", "a2_link_credential",
        "a3_license_check", "a3_compliance_review",
    }),
    dedupe_neighbours={
        "a1_mint_person":  "a1_dedupe_person",
        "a4_mint_binding": "a4_dedupe_binding",
    },
    node_prefix_to_module={
        "a1_": "vm.workflows.phase_a.nodes.a1_kyc",
        "a2_": "vm.workflows.phase_a.nodes.a2_credential",
        "a3_": "vm.workflows.phase_a.nodes.a3_operator",
        "a4_": "vm.workflows.phase_a.nodes.a4_binding",
    },
    db_schemas_to_probe=("identity", "platform", "audit", "credit", "compliance", "vault"),
)
