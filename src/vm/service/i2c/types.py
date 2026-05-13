"""i2c webhook request + response shapes.

The fields below are our best-effort match against the i2c integration
docs we have access to today. The verbatim wire format will be
reconciled when i2c onboarding completes; for now the shape is
expressive enough to drive a correct end-to-end decision + a stable
test surface.

The response wording (DECLINE_WITH_REASON, not AUTHORISE_WITH_REASON)
follows VM brief §3 (Decision response contract), pinned by ADR-016.
"""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class ReasonCode(str, Enum):
    """Stable codes the operator surfaces to the customer. Stays small;
    each is auditable via :ReasonCode in FalkorDB (per ADR-014).

    Note: rule-driven decisions also carry their own reason_code,
    chosen at rule authoring time. These constants are the ones the
    webhook itself emits for plumbing-level outcomes (card unknown,
    binding revoked, etc.) where no Rule fired."""

    # Plumbing outcomes — no Rule involved
    CARD_UNKNOWN       = "CARD_UNKNOWN"
    CARD_REVOKED       = "CARD_REVOKED"
    MERCHANT_UNKNOWN   = "MERCHANT_UNKNOWN"
    BINDING_REVOKED    = "BINDING_REVOKED"
    PERSON_FORGOTTEN   = "PERSON_FORGOTTEN"
    FACILITY_NOT_FOUND = "FACILITY_NOT_FOUND"
    FACILITY_FROZEN    = "FACILITY_FROZEN"
    DECISION_ERROR     = "DECISION_ERROR"


class AuthRequest(BaseModel):
    """i2c → VM authorisation request body. The order/spelling is our
    cut at i2c's contract; field names will be aliased once we get
    the canonical docs."""

    auth_request_id: str = Field(
        ...,
        min_length=4,
        max_length=128,
        description=(
            "i2c's unique id for this auth. Used as the idempotency "
            "key in audit.i2c_webhook — retries return the prior decision."
        ),
    )
    card_token: str = Field(..., min_length=4, max_length=128)
    i2c_merchant_id: str = Field(..., min_length=1, max_length=64)

    # i2c sends amount in minor units (cents for USD). Decimal at the
    # wire boundary keeps the engine's float-free invariants intact.
    amount_minor: int = Field(..., ge=1)
    currency: Literal["USD"] = "USD"
    mcc: str | None = Field(None, max_length=4, description="Merchant category code")

    # Optional context i2c may include
    pos_entry_mode: str | None = None
    country: str | None = Field(None, max_length=2)

    @field_validator("auth_request_id")
    @classmethod
    def _id_no_whitespace(cls, v: str) -> str:
        if any(c.isspace() for c in v):
            raise ValueError("auth_request_id must not contain whitespace")
        return v

    def amount_decimal(self) -> Decimal:
        """Convert minor units → major-unit Decimal for the rules
        engine, which works in major units (dollars, not cents)."""
        # USD has 2 decimal places; future ISO 4217 lookup will live here.
        return Decimal(self.amount_minor) / Decimal(100)


class AuthResponse(BaseModel):
    """VM → i2c authorisation decision body. The three decision states
    match VM brief §3 + ADR-016."""

    auth_request_id: str
    decision: Literal["AUTHORISE", "DECLINE", "DECLINE_WITH_REASON"]

    # Present on AUTHORISE (and on DECLINE_WITH_REASON if VM still
    # wants the underlying auth to clear at a reduced amount).
    approved_amount_minor: int | None = None

    # Stable code the operator can surface to the player. Always
    # present on DECLINE / DECLINE_WITH_REASON.
    reason_code: str | None = None

    # Cross-reference back to credit.limit_event (in the per-person
    # DB). Lets i2c — and a regulator — pull the full explain.
    vm_decision_id: UUID | None = None

    # Idempotency-replay marker: set to True if this response was
    # served out of audit.i2c_webhook rather than freshly evaluated.
    # Helps operators tell a retry from a fresh decision in logs.
    replayed: bool = False
