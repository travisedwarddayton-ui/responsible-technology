"""HMAC-SHA256 verification for the i2c webhook.

Tests use a deterministic per-test secret installed directly in
`platform.i2c_webhook_secret` and scrubbed in teardown. We rely on
the real DB because the candidate-key lookup IS the contract — a
unit test that mocks psycopg would skip the part most likely to
break in production (rotation grace, status='retired' acceptance).
"""

from __future__ import annotations

import os
import secrets
import time
from contextlib import contextmanager
from typing import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from vm.service.i2c.signing import (
    REPLAY_WINDOW_S,
    SignatureError,
    SignatureFailure,
    sign,
    verify,
)

SU_PLATFORM_DSN = os.getenv(
    "VM_TEST_SUPERUSER_PLATFORM_DSN",
    "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
)


@contextmanager
def _su_cursor() -> Iterator[psycopg.Cursor]:
    with psycopg.connect(SU_PLATFORM_DSN, row_factory=dict_row,
                         autocommit=False) as c, c.cursor() as cur:
        try:
            yield cur
            c.commit()
        except Exception:
            c.rollback()
            raise


@pytest.fixture
def install_active_secret() -> Iterator[tuple[UUID, bytes]]:
    """Yield (secret_id, key_bytes) for a freshly-installed active key.
    Retires it in teardown so the next test starts clean."""
    key_bytes = secrets.token_bytes(32)
    key_hex = key_bytes.hex()
    sid = uuid4()
    with _su_cursor() as cur:
        # Retire any pre-existing active secret first so the partial
        # unique index doesn't refuse our insert.
        cur.execute(
            "UPDATE platform.i2c_webhook_secret "
            "SET status = 'retired', retired_at = now() "
            "WHERE status = 'active'"
        )
        cur.execute(
            "INSERT INTO platform.i2c_webhook_secret (secret_id, key_hex, status) "
            "VALUES (%s, %s, 'active')",
            (str(sid), key_hex),
        )
    try:
        yield sid, key_bytes
    finally:
        with _su_cursor() as cur:
            cur.execute(
                "DELETE FROM platform.i2c_webhook_secret WHERE secret_id = %s",
                (str(sid),),
            )


# ── Happy path ──────────────────────────────────────────────────────────


def test_sign_then_verify_round_trips(install_active_secret) -> None:
    sid, key = install_active_secret
    body = b'{"auth_request_id":"abc","amount_minor":100}'
    ts, sig = sign(body=body, key_bytes=key)
    assert verify(body=body, timestamp_header=ts, signature_header=sig) == sid


def test_verify_returns_active_secret_id(install_active_secret) -> None:
    """The returned secret_id is what the audit row records — must match
    the row that actually validated, not e.g. always the active one."""
    sid, key = install_active_secret
    body = b"hello"
    ts, sig = sign(body=body, key_bytes=key)
    assert verify(body=body, timestamp_header=ts, signature_header=sig) == sid


# ── Header validation ──────────────────────────────────────────────────


def test_missing_both_headers_raises_missing(install_active_secret) -> None:
    with pytest.raises(SignatureError) as ei:
        verify(body=b"x", timestamp_header=None, signature_header=None)
    assert ei.value.kind is SignatureFailure.MISSING_HEADERS


def test_missing_signature_raises_missing(install_active_secret) -> None:
    with pytest.raises(SignatureError) as ei:
        verify(body=b"x", timestamp_header=str(int(time.time())),
               signature_header=None)
    assert ei.value.kind is SignatureFailure.MISSING_HEADERS


def test_non_integer_timestamp_is_malformed(install_active_secret) -> None:
    with pytest.raises(SignatureError) as ei:
        verify(body=b"x", timestamp_header="not-a-number",
               signature_header="sha256=" + "0"*64)
    assert ei.value.kind is SignatureFailure.MALFORMED_HEADER


def test_wrong_signature_prefix_is_malformed(install_active_secret) -> None:
    with pytest.raises(SignatureError) as ei:
        verify(body=b"x", timestamp_header=str(int(time.time())),
               signature_header="sha512=" + "0"*64)
    assert ei.value.kind is SignatureFailure.MALFORMED_HEADER


def test_wrong_signature_length_is_malformed(install_active_secret) -> None:
    with pytest.raises(SignatureError) as ei:
        verify(body=b"x", timestamp_header=str(int(time.time())),
               signature_header="sha256=" + "0"*40)  # too short
    assert ei.value.kind is SignatureFailure.MALFORMED_HEADER


def test_uppercase_hex_is_malformed(install_active_secret) -> None:
    """Spec requires lowercase. Surface a clear failure rather than
    silently accept."""
    with pytest.raises(SignatureError) as ei:
        verify(body=b"x", timestamp_header=str(int(time.time())),
               signature_header="sha256=" + "F"*64)
    assert ei.value.kind is SignatureFailure.MALFORMED_HEADER


# ── Replay defence ─────────────────────────────────────────────────────


def test_stale_timestamp_rejected(install_active_secret) -> None:
    _, key = install_active_secret
    body = b"x"
    old_ts = int(time.time()) - (REPLAY_WINDOW_S + 30)
    ts, sig = sign(body=body, key_bytes=key, timestamp=old_ts)
    with pytest.raises(SignatureError) as ei:
        verify(body=body, timestamp_header=ts, signature_header=sig)
    assert ei.value.kind is SignatureFailure.STALE_TIMESTAMP


def test_future_timestamp_rejected(install_active_secret) -> None:
    """Clock skew defence — too-far-future is just as bad as too-far-past."""
    _, key = install_active_secret
    body = b"x"
    future_ts = int(time.time()) + (REPLAY_WINDOW_S + 30)
    ts, sig = sign(body=body, key_bytes=key, timestamp=future_ts)
    with pytest.raises(SignatureError) as ei:
        verify(body=body, timestamp_header=ts, signature_header=sig)
    assert ei.value.kind is SignatureFailure.STALE_TIMESTAMP


# ── Signature mismatch ─────────────────────────────────────────────────


def test_signature_mismatch_rejected(install_active_secret) -> None:
    _, key = install_active_secret
    body = b"x"
    ts, _ = sign(body=body, key_bytes=key)
    bad_sig = "sha256=" + "0" * 64
    with pytest.raises(SignatureError) as ei:
        verify(body=body, timestamp_header=ts, signature_header=bad_sig)
    assert ei.value.kind is SignatureFailure.SIGNATURE_MISMATCH


def test_body_tampering_breaks_signature(install_active_secret) -> None:
    """The signature is over the body — flipping a byte must break it.
    This is the property the entire scheme protects."""
    _, key = install_active_secret
    body = b'{"amount_minor":100}'
    ts, sig = sign(body=body, key_bytes=key)
    tampered = b'{"amount_minor":999}'
    with pytest.raises(SignatureError) as ei:
        verify(body=tampered, timestamp_header=ts, signature_header=sig)
    assert ei.value.kind is SignatureFailure.SIGNATURE_MISMATCH


def test_timestamp_tampering_breaks_signature(install_active_secret) -> None:
    """The signature includes the timestamp — replaying with a fresh
    timestamp but the same body+sig must fail (the replay's whole point)."""
    _, key = install_active_secret
    body = b"x"
    ts, sig = sign(body=body, key_bytes=key, timestamp=int(time.time()) - 60)
    # Replay with a different (still-in-window) timestamp:
    new_ts = str(int(time.time()))
    with pytest.raises(SignatureError) as ei:
        verify(body=body, timestamp_header=new_ts, signature_header=sig)
    assert ei.value.kind is SignatureFailure.SIGNATURE_MISMATCH


# ── Secret rotation ────────────────────────────────────────────────────


def test_no_active_secret_raises(install_active_secret) -> None:
    """If we wipe every candidate, verify fails closed with a
    distinct failure code so the operator can tell a config bug from
    an attacker."""
    sid, key = install_active_secret
    # Retire the active secret AND age its retired_at past the grace
    with _su_cursor() as cur:
        cur.execute(
            "UPDATE platform.i2c_webhook_secret "
            "SET status='retired', retired_at = now() - interval '1 day' "
            "WHERE secret_id = %s",
            (str(sid),),
        )
    body = b"x"
    ts, sig = sign(body=body, key_bytes=key)
    with pytest.raises(SignatureError) as ei:
        verify(body=body, timestamp_header=ts, signature_header=sig)
    assert ei.value.kind is SignatureFailure.NO_ACTIVE_SECRET


def test_recently_retired_secret_still_validates(install_active_secret) -> None:
    """Rotation grace — a secret retired moments ago still verifies
    in-flight requests. Without this, every rotation drops live traffic."""
    sid, key = install_active_secret
    with _su_cursor() as cur:
        cur.execute(
            "UPDATE platform.i2c_webhook_secret "
            "SET status='retired', retired_at = now() "
            "WHERE secret_id = %s",
            (str(sid),),
        )
    body = b"x"
    ts, sig = sign(body=body, key_bytes=key)
    # No active key, but the retired one is still within the grace window
    assert verify(body=body, timestamp_header=ts, signature_header=sig) == sid
