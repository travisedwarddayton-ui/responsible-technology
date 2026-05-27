"""Phase C QATarget — checks the close-the-loop graph."""

from __future__ import annotations

from vm.workflows.qa_framework.checks import UUID_PK_COLLISION_FREE
from vm.workflows.qa_framework.target import QATarget


def _descriptor():
    from vm.workflows.phase_c.graph import get_phase_c_graph
    from vm.workflows.phase_c.state import PhaseCState
    from vm.workflows.qa_framework.descriptors import describe_compiled_graph
    return describe_compiled_graph(
        get_phase_c_graph(),
        state_fields=list(PhaseCState.__annotations__.keys()),
    )


PHASE_C_TARGET = QATarget(
    name="phase_c",
    descriptor_fn=_descriptor,
    db_expectations={
        "c1_idempotency_check": [
            ("audit", "transaction_posted", ("transaction_id",)),
        ],
        "c1_lookup_auth": [
            ("audit", "i2c_webhook", ("auth_request_id", "event_id", "decision")),
        ],
        "c2_drawdown_commit": [
            ("credit", "facility", ("facility_id", "person_id", "outstanding_balance", "status")),
            ("credit", "drawdown", ("drawdown_id", "facility_id", "amount", "drawn_at")),
        ],
    },
    intentionally_not_implemented=frozenset({"c4_reunderwrite_optional"}),
    dedupe_neighbours={
        # c2_drawdown_commit's INSERT uses uuid4() PK — collision-free
        "c2_drawdown_commit": UUID_PK_COLLISION_FREE,
    },
    node_prefix_to_module={
        "c1_": "vm.workflows.phase_c.nodes.steps",
        "c2_": "vm.workflows.phase_c.nodes.steps",
        "c3_": "vm.workflows.phase_c.nodes.steps",
        "c4_": "vm.workflows.phase_c.nodes.steps",
    },
    db_schemas_to_probe=("identity", "platform", "audit", "credit", "compliance"),
    audit_posture="per_node",
)
