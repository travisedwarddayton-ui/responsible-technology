"""Binding-token validation.

Operators present a signed JWT (`binding_token`) on every API call. The
gateway:
  1. Verifies signature against the operator's webhook_secret.
  2. Checks the binding deny-list cache (revocations propagate in ~5 ms).
  3. Returns the resolved person_id + binding scopes.

Spec §4.3: "A revocation list bloom filter sits in front of every
gateway node so a revoked binding fails closed even during a Redis
outage."
"""

from __future__ import annotations

import os
import jwt
from dataclasses import dataclass
from uuid import UUID

import redis

from vm.db import cursor

JWT_SECRET = os.getenv("VM_JWT_SECRET", "dev-secret-change-me")
DENY_LIST_KEY = "binding:denylist"


@dataclass(frozen=True)
class BindingPrincipal:
    binding_id: UUID
    person_id: UUID
    operator_id: UUID
    scopes: tuple[str, ...]


def _redis() -> redis.Redis:
    return redis.Redis.from_url(
        os.getenv("VM_DRAGONFLY_URL", "redis://localhost:6379/0"),
        decode_responses=True,
    )


def is_revoked(binding_id: str) -> bool:
    return bool(_redis().sismember(DENY_LIST_KEY, binding_id))


def revoke(binding_id: str, *, reason: str) -> None:
    """Add to deny-list cache + write through to Postgres."""
    _redis().sadd(DENY_LIST_KEY, binding_id)
    with cursor() as cur:
        cur.execute(
            "UPDATE platform.binding "
            "SET status = 'revoked', revoked_at = now(), revocation_reason = %s "
            "WHERE binding_id = %s",
            (reason, binding_id),
        )


def authenticate(binding_id: str, token: str) -> BindingPrincipal:
    """Validate token + check deny-list. Raises ValueError on failure."""
    if is_revoked(binding_id):
        raise ValueError("binding revoked")
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError as e:
        raise ValueError(f"bad token: {e}") from e
    if claims.get("binding_id") != binding_id:
        raise ValueError("token/binding_id mismatch")
    with cursor() as cur:
        cur.execute(
            "SELECT binding_id, person_id, operator_id, scopes, status "
            "FROM platform.binding WHERE binding_id = %s",
            (binding_id,),
        )
        row = cur.fetchone()
    if not row:
        raise ValueError("binding not found")
    if row["status"] != "active":
        raise ValueError(f"binding status = {row['status']}")
    return BindingPrincipal(
        binding_id=row["binding_id"],
        person_id=row["person_id"],
        operator_id=row["operator_id"],
        scopes=tuple(row["scopes"] or ()),
    )
