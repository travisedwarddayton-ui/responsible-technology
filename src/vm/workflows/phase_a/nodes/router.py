"""Trigger router — fans the workflow into one of three subpaths."""

from __future__ import annotations

from typing import Literal

from vm.workflows.phase_a.state import PhaseAState


def route_on_trigger(state: PhaseAState) -> Literal["a1", "a3", "a4"]:
    """Dispatch on `state["trigger"]`.

    Three valid entry causes per the patent's §A breakdown:

      kyc_completed   → A1 person-mint then A2 credential
      operator_signup → A3 operator onboarding
      binding_request → A4 binding creation

    Anything else raises — we fail-closed rather than route to a
    'default' that silently does nothing.
    """
    t = state.get("trigger")
    if t == "kyc_completed":
        return "a1"
    if t == "operator_signup":
        return "a3"
    if t == "binding_request":
        return "a4"
    raise ValueError(
        f"phase_a trigger_router: unknown trigger {t!r}. "
        "Valid: kyc_completed, operator_signup, binding_request."
    )
