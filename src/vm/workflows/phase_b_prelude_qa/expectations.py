"""Phase B prelude QATarget — checks the 5-node B0-B4 graph."""

from __future__ import annotations

from vm.workflows.qa_framework.target import QATarget


def _descriptor():
    from vm.workflows.phase_b_prelude.graph import get_phase_b_prelude_graph
    from vm.workflows.phase_b_prelude.state import PhaseBPreludeState
    from vm.workflows.qa_framework.descriptors import describe_compiled_graph
    return describe_compiled_graph(
        get_phase_b_prelude_graph(),
        state_fields=list(PhaseBPreludeState.__annotations__.keys()),
    )


PHASE_B_PRELUDE_TARGET = QATarget(
    name="phase_b_prelude",
    descriptor_fn=_descriptor,
    db_expectations={
        # b1_idempotency_check reads audit.i2c_webhook
        "b1_idempotency_check": [
            ("audit", "i2c_webhook", ("auth_request_id", "event_id")),
        ],
        # b3_resolve_binding reads platform.binding ⨝ platform.operator
        # via vm.service.i2c.resolver — same cross-DB story as Phase A's
        # person_registry finding; the resolver targets vm_platform DB.
        # We leave this as a known cross-DB finding the QA will surface.
        "b3_resolve_binding": [
            ("platform", "binding",  ("binding_id", "person_id",
                                       "operator_id", "operator_player_id", "status")),
            ("platform", "i2c_card", ("card_token", "person_id", "status")),
            ("platform", "operator", ("operator_id", "i2c_merchant_id", "status")),
        ],
    },
    intentionally_not_implemented=frozenset(),  # All 5 prelude nodes ARE implemented
    dedupe_neighbours={},  # No mutations in the prelude — all reads + validation
    node_prefix_to_module={
        "b0_": "vm.workflows.phase_b_prelude.nodes.b0_hmac",
        "b1_": "vm.workflows.phase_b_prelude.nodes.b1_idempotency",
        "b2_": "vm.workflows.phase_b_prelude.nodes.b2_normalise",
        "b3_": "vm.workflows.phase_b_prelude.nodes.b3_resolve",
        "b4_": "vm.workflows.phase_b_prelude.nodes.b4_db_scope",
    },
    db_schemas_to_probe=("identity", "platform", "audit", "credit"),
    audit_posture="per_node",   # Prelude does per-node audit (low frequency, high value)
)
