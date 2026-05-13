"""(card_token, i2c_merchant_id) → (person_id, operator_id, binding_id).

Pre-flight to the decisioning step. Three failure modes — all
distinct from "the rules engine said decline":

    - card_token absent from platform.i2c_card
    - card_token present but status='revoked'
    - card_token's person was forgotten (registry status='deleted')
    - i2c_merchant_id absent from platform.operator
    - operator + person have no active binding

Each maps to a distinct ReasonCode so the operator + auditor can
distinguish "we don't know you" from "your rule fired".

The lookup runs against `vm_platform` because all four tables
(i2c_card, operator, binding, person_registry) are platform-scoped
per ADR-017. The function returns a dataclass instead of raising so
the router can record the failure in audit.i2c_webhook before
emitting the DECLINE response — that audit ride-along is the
proof-of-handling trail i2c + regulators rely on.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from enum import Enum
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger("vm.service.i2c.resolver")

PLATFORM_DSN = os.getenv(
    "VM_PLATFORM_DATABASE_URL",
    "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
)


class ResolutionFailure(str, Enum):
    """Map directly to audit.i2c_webhook.resolution_failure values."""
    CARD_UNKNOWN     = "card_unknown"
    CARD_REVOKED     = "card_revoked"
    MERCHANT_UNKNOWN = "merchant_unknown"
    NO_BINDING       = "no_binding"
    PERSON_FORGOTTEN = "person_forgotten"


@dataclass(frozen=True)
class ResolutionResult:
    """Either a successful (ok=True) resolution with the three ids
    populated, or a failure with the discriminator filled in."""
    ok: bool
    failure: ResolutionFailure | None = None
    person_id: UUID | None = None
    operator_id: UUID | None = None
    binding_id: UUID | None = None

    @classmethod
    def succeeded(cls, *, person_id: UUID, operator_id: UUID, binding_id: UUID) -> "ResolutionResult":
        return cls(ok=True, person_id=person_id,
                   operator_id=operator_id, binding_id=binding_id)

    @classmethod
    def failed(cls, kind: ResolutionFailure) -> "ResolutionResult":
        return cls(ok=False, failure=kind)


def resolve_binding(
    *,
    card_token: str,
    i2c_merchant_id: str,
    dsn: str | None = None,
) -> ResolutionResult:
    """Single-trip lookup against vm_platform. Read-only.

    Resolution is intentionally NOT a JOIN that returns a single
    failure / success — we want to know WHICH lookup failed so the
    audit row carries the discriminator. A four-step procedure with
    early returns is also easier to read at 3am when paged.
    """
    with psycopg.connect(dsn or PLATFORM_DSN, row_factory=dict_row) as c, c.cursor() as cur:
        # 1 ── card_token must exist and be active
        cur.execute(
            "SELECT person_id, status FROM platform.i2c_card "
            "WHERE card_token = %s",
            (card_token,),
        )
        card = cur.fetchone()
        if card is None:
            return ResolutionResult.failed(ResolutionFailure.CARD_UNKNOWN)
        if card["status"] != "active":
            return ResolutionResult.failed(ResolutionFailure.CARD_REVOKED)
        person_id: UUID = card["person_id"]

        # 2 ── Person must be active in the registry (not forgotten)
        cur.execute(
            "SELECT 1 FROM platform.person_registry "
            "WHERE person_id = %s AND status = 'active'",
            (person_id,),
        )
        if cur.fetchone() is None:
            return ResolutionResult.failed(ResolutionFailure.PERSON_FORGOTTEN)

        # 3 ── operator must exist for the i2c_merchant_id
        cur.execute(
            "SELECT operator_id FROM platform.operator "
            "WHERE i2c_merchant_id = %s",
            (i2c_merchant_id,),
        )
        op = cur.fetchone()
        if op is None:
            return ResolutionResult.failed(ResolutionFailure.MERCHANT_UNKNOWN)
        operator_id: UUID = op["operator_id"]

        # 4 ── A live binding must exist for (person, operator)
        cur.execute(
            "SELECT binding_id FROM platform.binding "
            "WHERE person_id = %s AND operator_id = %s AND status = 'active' "
            "ORDER BY bound_at DESC LIMIT 1",
            (person_id, operator_id),
        )
        bind = cur.fetchone()
        if bind is None:
            return ResolutionResult.failed(ResolutionFailure.NO_BINDING)

        return ResolutionResult.succeeded(
            person_id=person_id,
            operator_id=operator_id,
            binding_id=bind["binding_id"],
        )
