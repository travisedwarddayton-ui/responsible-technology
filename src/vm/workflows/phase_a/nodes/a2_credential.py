"""Phase A2 — Portable credential issuance (i2c card).

Per docs §A2: i2c provisions the card; we hold the linkage. The
production write path (i2c API client + `platform.i2c_card` insert) is
not yet in the codebase — only the *reverse-direction* resolver at
`vm.service.i2c.resolver` exists, which reads card_token → person at
decision time.

These three nodes therefore fail-closed with `not_implemented` rather
than fabricating an i2c call. The QA graph will flag the gap and the
refinement plan will recommend the production write path.
"""

from __future__ import annotations

import logging

from vm.workflows.phase_a.nodes.audit import emit_audit
from vm.workflows.phase_a.state import PhaseAState

log = logging.getLogger("vm.workflows.phase_a.a2")


_NOT_IMPL_REASON = (
    "i2c card-issuance write path is not yet implemented; "
    "platform.i2c_card writes are read-only from the resolver's "
    "perspective. See QA refinement plan."
)


def a2_request_card(state: PhaseAState) -> PhaseAState:
    """Would POST to i2c's card-provisioning API. Not built."""
    if state.get("error") or not state.get("person_id"):
        return {}

    return {
        "credential_status": "not_implemented",
        **emit_audit(
            state,
            node_name="a2_request_card",
            action="A2_REQUEST_CARD_NOT_IMPLEMENTED",
            resource_type="i2c.card_request",
            resource_id=state["person_id"],
            status="not_implemented",
            payload={"reason": _NOT_IMPL_REASON},
        ),
    }


def a2_await_provisioned(state: PhaseAState) -> PhaseAState:
    """Would await i2c's card.provisioned webhook. Not built."""
    if state.get("error") or not state.get("person_id"):
        return {}

    return emit_audit(
        state,
        node_name="a2_await_provisioned",
        action="A2_AWAIT_PROVISIONED_NOT_IMPLEMENTED",
        resource_type="i2c.card_request",
        resource_id=state.get("credential_request_id"),
        status="not_implemented",
        payload={"reason": _NOT_IMPL_REASON},
    )


def a2_link_credential(state: PhaseAState) -> PhaseAState:
    """Would INSERT INTO platform.i2c_card. Not built."""
    if state.get("error") or not state.get("person_id"):
        return {}

    return emit_audit(
        state,
        node_name="a2_link_credential",
        action="A2_LINK_CREDENTIAL_NOT_IMPLEMENTED",
        resource_type="platform.i2c_card",
        resource_id=state["person_id"],
        status="not_implemented",
        payload={"reason": _NOT_IMPL_REASON},
    )
