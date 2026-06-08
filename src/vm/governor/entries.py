"""Entry adapters — map a trigger payload into a GovernorState seed.

One adapter per trigger type. The adapter does ONE thing: produce
the INPUT region of GovernorState. The rest of the graph (loaders,
regulators, effects) is identical regardless of trigger.

Adding a new trigger = adding a new adapter here. The core graph
does not change.
"""

from __future__ import annotations

from vm.config import DEFAULT_JURISDICTION

from decimal import Decimal
from typing import Any
from uuid import UUID

from vm.governor.state import GovernorState


def entry_from_decision(
    *,
    person_id: UUID | str,
    drawdown_amount_minor: int,
    binding_id: UUID | str | None = None,
    jurisdiction: str | None = None,
    effect_mode: str = "live",
) -> GovernorState:
    """From a POST /webhooks/i2c/decision payload."""
    return {
        "entry_type":            "decision",
        "effect_mode":           effect_mode,  # type: ignore[typeddict-item]
        "person_id":             str(person_id),
        "actor_id":              f"i2c:{binding_id}" if binding_id else "i2c:unknown",
        "event_ctx":             {"drawdown": {
            "amount": float(Decimal(drawdown_amount_minor) / Decimal(100)),
        }},
        "jurisdiction_override": jurisdiction,
    }


def entry_from_posted(
    *,
    person_id: UUID | str,
    posted_amount_minor: int,
    binding_id: UUID | str | None = None,
    effect_mode: str = "live",
) -> GovernorState:
    """From a POST /webhooks/i2c/transaction-posted payload.

    Posted-event regulation: did the actual posting (which may differ
    from the auth) change anyone's eligibility going forward? The
    same governor decides. The decision shape is the same; what
    changes is the event_ctx — 'limit_change' rather than 'drawdown'.
    """
    return {
        "entry_type":  "posted",
        "effect_mode": effect_mode,  # type: ignore[typeddict-item]
        "person_id":   str(person_id),
        "actor_id":    f"i2c-posted:{binding_id}" if binding_id else "i2c-posted",
        "event_ctx":   {"limit_change": {
            "posted_amount": float(Decimal(posted_amount_minor) / Decimal(100)),
        }},
    }


def entry_from_simulate(
    *,
    person_id: UUID | str,
    amount: float,
    jurisdiction: str = DEFAULT_JURISDICTION,
    actor_id: str = "simulate:anonymous",
) -> GovernorState:
    """From a POST /v1/decisions/simulate request.

    Always dry-run. The analyst gets the decision + audit-trail
    projection WITHOUT writing to durable state.
    """
    return {
        "entry_type":            "simulate",
        "effect_mode":           "dry-run",
        "person_id":             str(person_id),
        "actor_id":              actor_id,
        "event_ctx":             {"drawdown": {"amount": float(amount)}},
        "jurisdiction_override": jurisdiction,
    }


def entry_from_reuw(
    *,
    person_id: UUID | str,
    feature_name: str,
    new_value: Any,
    actor_id: str = "reuw:stream",
) -> GovernorState:
    """From a continuous re-underwriting threshold-crossing event.

    No human-initiated drawdown; the trigger is a feature change.
    The governor re-decides against the new feature value and emits
    any limit mutation that follows.
    """
    return {
        "entry_type":  "reuw",
        "effect_mode": "live",
        "person_id":   str(person_id),
        "actor_id":    actor_id,
        "event_ctx":   {"limit_change": {
            "trigger": feature_name,
            "value":   new_value,
        }},
    }
