"""Exit adapters — project a completed GovernorState into the response
shape the caller expects.

One adapter per caller type. The adapter reads only fields the contract
guarantees are present at end-of-graph; it does not invoke any nodes.

These are pure functions, separately testable.
"""

from __future__ import annotations

from typing import Any

from vm.governor.state import GovernorState


def exit_to_auth_response(state: GovernorState, *, auth_request_id: str) -> dict:
    """Project for i2c's decision webhook response (AuthResponse shape).

    Conscious choice to return a dict (not the AuthResponse Pydantic
    model) so the caller can mix this with idempotency/replay flags
    before building the model. The router layer owns the model
    construction — same posture as Phase B.
    """
    decision = state.get("decision", "AUTHORISE")
    return {
        "auth_request_id":      auth_request_id,
        "decision":             decision,
        "reason_code":          state.get("reason_code"),
        "approved_amount_minor": None
            if decision == "DECLINE"
            else _amount_from_event(state),
        "vm_decision_id":       state.get("limit_event_id"),
    }


def exit_to_simulate_response(state: GovernorState) -> dict:
    """Project for the simulate endpoint (SimulateResponse shape)."""
    winner = state.get("winning_rule") or {}
    contributing = (
        (state.get("tier1_firings") or []) +
        (state.get("tier2_firings") or [])
    )
    return {
        "decision":              state.get("decision", "AUTHORISE"),
        "reason_code":           state.get("reason_code"),
        "winning_rule_id":       winner.get("rule_id"),
        "winning_rule_name":     winner.get("rule_name"),
        "contributing_rule_ids": [f["rule_id"] for f in contributing],
        "shadow_rule_ids":       [f["rule_id"] for f in (state.get("shadow_firings") or [])],
        "feature_snapshot":      _flatten_features(state),
        "rule_versions_hash":    state.get("rule_versions_hash"),
        "compiled_artifact_id":  state.get("compiled_artifact_id"),
        "simulated":             True,
        "disclosure_text":       state.get("disclosure_text"),
    }


def exit_to_posted_summary(state: GovernorState) -> dict:
    """Project for the transaction-posted webhook response."""
    return {
        "decision":              state.get("decision"),
        "reason_code":           state.get("reason_code"),
        "vm_decision_id":        state.get("limit_event_id"),
        "compiled_artifact_id":  state.get("compiled_artifact_id"),
        "audit_sequence_no":     state.get("audit_sequence_no"),
    }


# ── Helpers ────────────────────────────────────────────────────────────


def _amount_from_event(state: GovernorState) -> int | None:
    """For decision-type entries, the amount is in event_ctx.drawdown.amount
    (major units). Convert back to minor for the i2c response."""
    drawdown = (state.get("event_ctx") or {}).get("drawdown") or {}
    amount = drawdown.get("amount")
    if amount is None:
        return None
    return int(round(float(amount) * 100))


def _flatten_features(state: GovernorState) -> dict[str, Any]:
    """Collect feature values from per-firing snapshots into one dict
    so the analyst sees what the regulator bound against."""
    out: dict[str, Any] = {}
    for f in (state.get("tier1_firings") or []) + (state.get("tier2_firings") or []):
        for k, v in (f.get("feature_snapshot") or {}).items():
            out[k] = v
    return out
