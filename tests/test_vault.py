"""Spec §6.6 — vault round-trip + lookup-hash + key-isolation tests."""
from __future__ import annotations

import os
import secrets
import uuid

import pytest

from vm.compliance import (
    LocalAESGCMBackend,
    Vault,
    hash_for_lookup,
)
import vm.compliance.vault as vault_mod
from vm.db import cursor

INTEGRATION = os.getenv("VM_INTEGRATION_TESTS", "1") == "1"


# ── Pure / no-DB ──────────────────────────────────────────────────────────

def test_hash_for_lookup_is_deterministic():
    a = hash_for_lookup("123-45-6789", namespace="national_id")
    b = hash_for_lookup("123-45-6789", namespace="national_id")
    assert a == b
    assert len(a) == 64  # sha256 hex


def test_hash_for_lookup_namespace_segregates():
    a = hash_for_lookup("123-45-6789", namespace="national_id")
    b = hash_for_lookup("123-45-6789", namespace="card_pan")
    assert a != b, "different namespaces must produce different digests"


def test_hash_for_lookup_requires_namespace():
    with pytest.raises(ValueError, match="namespace is required"):
        hash_for_lookup("anything", namespace="")


def test_aesgcm_backend_round_trip(monkeypatch):
    """Plain encrypt/decrypt without touching Postgres."""
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", secrets.token_hex(32))
    backend = LocalAESGCMBackend()
    ct, ver = backend.encrypt(b"top-secret")
    assert ver == 1
    assert backend.decrypt(ct, ver) == b"top-secret"


def test_aesgcm_backend_picks_highest_version(monkeypatch):
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", secrets.token_hex(32))
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V3", secrets.token_hex(32))
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V2", secrets.token_hex(32))
    backend = LocalAESGCMBackend()
    assert backend.active_key_version() == 3


def test_aesgcm_backend_rejects_short_keys(monkeypatch):
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", "deadbeef")  # 4 bytes
    with pytest.raises(ValueError, match="32-byte"):
        LocalAESGCMBackend()


def test_aesgcm_backend_requires_at_least_one_key(monkeypatch):
    # Clear all VM_VAULT_KEY_HEX_V* vars
    for k in list(os.environ):
        if k.startswith("VM_VAULT_KEY_HEX_V"):
            monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="no vault keys"):
        LocalAESGCMBackend()


def test_old_key_still_decrypts_after_rotation(monkeypatch):
    """Encrypt under v1, add v2, ensure v1 ciphertext still decrypts."""
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", secrets.token_hex(32))
    backend1 = LocalAESGCMBackend()
    ct, ver = backend1.encrypt(b"legacy")
    assert ver == 1

    monkeypatch.setenv("VM_VAULT_KEY_HEX_V2", secrets.token_hex(32))
    backend2 = LocalAESGCMBackend()
    assert backend2.active_key_version() == 2
    # Old v1 ciphertext readable under v2-active backend
    assert backend2.decrypt(ct, 1) == b"legacy"


# ── Integration with Postgres ────────────────────────────────────────────

@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_vault_put_get_round_trip(monkeypatch):
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", secrets.token_hex(32))
    vault_mod.reset_for_test()
    v = vault_mod.default_vault()
    sid = uuid.uuid4()
    try:
        vid = v.put(sid, "national_id", "555-12-3456")
        assert isinstance(vid, uuid.UUID)
        assert v.get(sid, "national_id") == "555-12-3456"
        # Update path
        v.put(sid, "national_id", "999-99-9999")
        assert v.get(sid, "national_id") == "999-99-9999"
        # Missing field
        assert v.get(sid, "card_pan") is None
        assert v.delete(sid, "national_id") is True
        assert v.get(sid, "national_id") is None
    finally:
        with cursor() as cur:
            cur.execute("DELETE FROM vault.encrypted_blob WHERE subject_id = %s",
                        (str(sid),))


@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_vault_subjects_are_isolated(monkeypatch):
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", secrets.token_hex(32))
    vault_mod.reset_for_test()
    v = vault_mod.default_vault()
    s1, s2 = uuid.uuid4(), uuid.uuid4()
    try:
        v.put(s1, "national_id", "alice-id")
        v.put(s2, "national_id", "bob-id")
        assert v.get(s1, "national_id") == "alice-id"
        assert v.get(s2, "national_id") == "bob-id"
    finally:
        with cursor() as cur:
            cur.execute("DELETE FROM vault.encrypted_blob "
                        "WHERE subject_id IN (%s, %s)", (str(s1), str(s2)))


@pytest.mark.skipif(not INTEGRATION, reason="needs live postgres")
def test_register_active_key_records_fingerprint(monkeypatch):
    """Bootstrap step 3e — registry row contains the right fingerprint."""
    import hashlib
    key = secrets.token_hex(32)
    monkeypatch.setenv("VM_VAULT_KEY_HEX_V1", key)
    vault_mod.reset_for_test()
    info = vault_mod.register_active_key()
    expected_fp = hashlib.sha256(bytes.fromhex(key)).hexdigest()
    assert info["fingerprint"] == expected_fp
    assert info["status"] == "active"

    # Cleanup so subsequent tests don't see this fp
    with cursor() as cur:
        cur.execute("DELETE FROM vault.key_registry WHERE fingerprint = %s",
                    (expected_fp,))
