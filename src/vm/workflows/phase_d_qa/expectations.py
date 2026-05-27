"""Phase D QATarget — checks the broadcast graph."""

from __future__ import annotations

from vm.workflows.qa_framework.target import QATarget


def _descriptor():
    from vm.workflows.phase_d.graph import get_phase_d_graph
    from vm.workflows.phase_d.state import PhaseDState
    from vm.workflows.qa_framework.descriptors import describe_compiled_graph
    return describe_compiled_graph(
        get_phase_d_graph(),
        state_fields=list(PhaseDState.__annotations__.keys()),
    )


PHASE_D_TARGET = QATarget(
    name="phase_d",
    descriptor_fn=_descriptor,
    db_expectations={
        # Each event resolver hits platform.binding ⨝ platform.operator
        "d1_limit_changed":    [
            ("platform", "binding",  ("binding_id", "operator_id", "person_id", "status")),
            ("platform", "operator", ("operator_id", "api_endpoint", "webhook_secret_id")),
        ],
        "d2_self_excluded":    [
            ("platform", "binding",  ("binding_id", "operator_id", "person_id", "status")),
            ("platform", "operator", ("operator_id", "api_endpoint", "webhook_secret_id")),
        ],
        "d3_binding_revoked":  [
            ("platform", "binding",  ("binding_id", "operator_id", "person_id", "status")),
            ("platform", "operator", ("operator_id", "api_endpoint", "webhook_secret_id")),
        ],
        "d4_denylist_changed": [
            ("platform", "binding",  ("binding_id", "operator_id", "person_id", "status")),
            ("platform", "operator", ("operator_id", "api_endpoint", "webhook_secret_id", "status")),
        ],
    },
    intentionally_not_implemented=frozenset(),
    dedupe_neighbours={},   # no mutations — Phase D is read + outbound HTTP only
    node_prefix_to_module={
        "d1_": "vm.workflows.phase_d.nodes.d_events",
        "d2_": "vm.workflows.phase_d.nodes.d_events",
        "d3_": "vm.workflows.phase_d.nodes.d_events",
        "d4_": "vm.workflows.phase_d.nodes.d_events",
        "fan_out_webhooks":    "vm.workflows.phase_d.nodes.d_events",
        "summarise_broadcast": "vm.workflows.phase_d.nodes.d_events",
    },
    db_schemas_to_probe=("identity", "platform", "audit", "credit"),
    audit_posture="per_node",
)
