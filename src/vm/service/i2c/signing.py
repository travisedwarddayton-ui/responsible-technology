"""HMAC-SHA256 verification for i2c webhook requests.

The contract (chosen by us; will be tweaked when we get i2c integration
docs — the wire format is opaque here):

    Headers sent by i2c on every webhook:
      X-i2c-Timestamp: <unix_seconds>
      X-i2c-Signature: sha256=<hex_lower>

    Signed payload:
      "<unix_seconds>\\n<request_body_bytes>"

    Verification:
      1. Reject if timestamp is more than REPLAY_WINDOW_S seconds
         away from now (defends against replayed requests).
      2. Compute hmac.new(active_key, signed_payload, sha256).hexdigest().
      3. Constant-time compare against the header value.
      4. If active key fails, try every still-in-grace retired key
         (rotation tolerance). Reject if all fail.

`verify` returns the secret_id that validated, so the audit row can
record which key was used (forensics during a key rotation).

Constants are module-level so tests can monkey-patch the replay window
without poking through psycopg.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from dataclasses import dataclass
from enum import Enum
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger("vm.service.i2c.signing")

# How far in either direction a timestamp can drift before we reject.
# 5 minutes mirrors the Stripe / GitHub webhook conventions and is the
# right tradeoff between clock-skew tolerance and replay risk.
REPLAY_WINDOW_S = int(os.getenv("VM_I2C_REPLAY_WINDOW_S", "300"))

# When a secret is `status='retired'` we still accept signatures made
# with it for this long, so requests in flight during a rotation finish.
ROTATION_GRACE_S = int(os.getenv("VM_I2C_ROTATION_GRACE_S", "300"))

# Read from vm_platform — same DSN convention as registry.py.
PLATFORM_DSN = os.getenv(
    "VM_PLATFORM_DATABASE_URL",
    "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
)


class SignatureFailure(str, Enum):
    """Discrete failure modes so the audit row records WHY we rejected."""
    MISSING_HEADERS    = "missing"
    MALFORMED_HEADER   = "malformed"
    STALE_TIMESTAMP    = "stale"
    SIGNATURE_MISMATCH = "mismatch"
    NO_ACTIVE_SECRET   = "no_secret"


class SignatureError(Exception):
    """Signature verification failed. `kind` is a SignatureFailure code
    suitable for landing in audit.i2c_webhook.signature_failure."""
    def __init__(self, kind: SignatureFailure, detail: str = ""):
        super().__init__(f"{kind.value}: {detail}".rstrip(": "))
        self.kind = kind


@dataclass(frozen=True)
class _Key:
    secret_id: UUID
    key_bytes: bytes
    status: str
    retired_at_epoch: float | None  # None if active


def _load_candidate_keys(
    *,
    dsn: str | None = None,
    now: float | None = None,
) -> list[_Key]:
    """Active secret + any retired secrets still within the grace window."""
    now_ = now or time.time()
    grace_cutoff = now_ - ROTATION_GRACE_S
    out: list[_Key] = []
    with psycopg.connect(dsn or PLATFORM_DSN, row_factory=dict_row) as c, c.cursor() as cur:
        cur.execute(
            "SELECT secret_id, key_hex, status, retired_at "
            "FROM platform.i2c_webhook_secret "
            "WHERE status = 'active' "
            "   OR (status = 'retired' AND retired_at > to_timestamp(%s))",
            (grace_cutoff,),
        )
        for row in cur.fetchall():
            try:
                kb = bytes.fromhex(row["key_hex"])
            except ValueError:
                log.error("secret %s has malformed key_hex; skipping", row["secret_id"])
                continue
            out.append(_Key(
                secret_id=row["secret_id"],
                key_bytes=kb,
                status=row["status"],
                retired_at_epoch=row["retired_at"].timestamp() if row["retired_at"] else None,
            ))
    return out


def _signed_payload(timestamp_header: str, body: bytes) -> bytes:
    """Concatenate timestamp + LF + body — single canonical form."""
    return timestamp_header.encode("utf-8") + b"\n" + body


def sign(*, body: bytes, key_bytes: bytes, timestamp: int | None = None) -> tuple[str, str]:
    """Produce (timestamp_str, signature_header) for a request body.

    Returns the values an i2c client (or our test suite) would put in
    X-i2c-Timestamp / X-i2c-Signature respectively.
    """
    ts = str(int(timestamp if timestamp is not None else time.time()))
    mac = hmac.new(key_bytes, _signed_payload(ts, body), hashlib.sha256)
    return ts, f"sha256={mac.hexdigest()}"


def verify(
    *,
    body: bytes,
    timestamp_header: str | None,
    signature_header: str | None,
    now: float | None = None,
    dsn: str | None = None,
) -> UUID:
    """Verify the signature for a webhook request body. Returns the
    secret_id that validated. Raises SignatureError on any failure.

    Callers MUST persist the SignatureError.kind into
    audit.i2c_webhook.signature_failure before returning a 401.
    """
    if not timestamp_header or not signature_header:
        raise SignatureError(
            SignatureFailure.MISSING_HEADERS,
            "X-i2c-Timestamp and X-i2c-Signature both required",
        )

    # Timestamp parse
    try:
        ts = int(timestamp_header)
    except ValueError as e:
        raise SignatureError(SignatureFailure.MALFORMED_HEADER, str(e)) from e

    now_ = now or time.time()
    if abs(now_ - ts) > REPLAY_WINDOW_S:
        raise SignatureError(
            SignatureFailure.STALE_TIMESTAMP,
            f"timestamp drift {abs(now_ - ts):.1f}s > {REPLAY_WINDOW_S}s",
        )

    # Signature parse — accept "sha256=<hex>" exact prefix only.
    prefix = "sha256="
    if not signature_header.startswith(prefix):
        raise SignatureError(
            SignatureFailure.MALFORMED_HEADER,
            f"signature header must start with {prefix!r}",
        )
    expected_hex = signature_header[len(prefix):].strip()
    # Strict lowercase — accepting uppercase would normalise a malformed
    # request and is the kind of leniency that masks integration bugs.
    if len(expected_hex) != 64 or any(c not in "0123456789abcdef" for c in expected_hex):
        raise SignatureError(
            SignatureFailure.MALFORMED_HEADER,
            "signature must be 64 lowercase hex chars after the prefix",
        )

    payload = _signed_payload(timestamp_header, body)
    candidates = _load_candidate_keys(dsn=dsn, now=now_)
    if not candidates:
        raise SignatureError(
            SignatureFailure.NO_ACTIVE_SECRET,
            "no active or in-grace HMAC secret in platform.i2c_webhook_secret",
        )

    for key in candidates:
        computed = hmac.new(key.key_bytes, payload, hashlib.sha256).hexdigest()
        if hmac.compare_digest(computed, expected_hex):
            return key.secret_id

    raise SignatureError(
        SignatureFailure.SIGNATURE_MISMATCH,
        "no candidate HMAC key validated the signature",
    )
