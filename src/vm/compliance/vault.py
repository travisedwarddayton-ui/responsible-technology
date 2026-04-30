"""Spec §6.6 — data-minimisation vault.

Operational tables (identity.person, identity.document, …) MUST NOT hold
raw PII. They hold:
  * a deterministic *lookup hash* (HMAC-SHA256, namespace-segregated),
  * and optionally a vault_id pointing to vault.encrypted_blob.

The vault interface is the same in dev and prod — only the key source
differs:
  * Dev:  VM_VAULT_KEY_HEX env var (32 bytes hex). Stored alongside other
          docker-compose dev secrets.
  * Prod: AWS KMS / HashiCorp Vault Transit / GCP KMS. Implementations
          subclass VaultBackend and override _get_active_key().

This module is the *abstraction*. The dev backend is wired by default.

Use:
    >>> from vm.compliance import default_vault, hash_for_lookup
    >>> v = default_vault()
    >>> vid = v.put(subject_id, "national_id", "123-45-6789")
    >>> v.get(subject_id, "national_id")
    '123-45-6789'
    >>> hash_for_lookup("123-45-6789", namespace="national_id")
    '8e29...c4'

Key rotation: bump VM_VAULT_KEY_HEX_V<n>; new puts use the latest version,
old reads still work via key_registry.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from vm.db import cursor

NONCE_BYTES = 12  # AES-GCM standard


# ── Lookup hash (deterministic; safe to put in indexed columns) ─────────

def _lookup_salt(namespace: str) -> bytes:
    """Per-namespace HMAC key. Sourced from VM_VAULT_LOOKUP_SALT (a single
    server-side secret) plus the namespace string so two different field
    types hashing the same value don't collide."""
    base = os.environ.get("VM_VAULT_LOOKUP_SALT", "dev-lookup-salt-change-me")
    return hashlib.sha256(f"{base}|{namespace}".encode("utf-8")).digest()


def hash_for_lookup(plaintext: str, *, namespace: str) -> str:
    """HMAC-SHA256 hex digest. Deterministic per (plaintext, namespace).

    Use as the operational lookup key (e.g. identity.person.national_id_hash).
    Different namespaces produce different digests for the same plaintext.
    """
    if not namespace:
        raise ValueError("namespace is required (HMAC keys are namespace-segregated)")
    return hmac.new(
        _lookup_salt(namespace),
        plaintext.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


# ── Backend interface ──────────────────────────────────────────────────

@dataclass(frozen=True)
class VaultKey:
    version: int
    raw: bytes  # 32 bytes for AES-256-GCM


class VaultBackend(Protocol):
    def encrypt(self, plaintext: bytes) -> tuple[bytes, int]: ...
    def decrypt(self, ciphertext: bytes, key_version: int) -> bytes: ...
    def active_key_version(self) -> int: ...


class LocalAESGCMBackend:
    """Dev backend. Single key from VM_VAULT_KEY_HEX_V<n>; rotation by
    setting a higher VM_VAULT_KEY_HEX_V<n+1> alongside the old one.

    Production should swap to a KMS-backed implementation that satisfies
    the same interface — no call sites need to change.
    """

    ENV_PREFIX = "VM_VAULT_KEY_HEX_V"

    def __init__(self) -> None:
        self._keys = self._load_keys()
        if not self._keys:
            raise RuntimeError(
                "no vault keys configured. Set VM_VAULT_KEY_HEX_V1 to a "
                "32-byte hex string (64 chars). For dev: "
                "`python -c 'import secrets; print(secrets.token_hex(32))'`"
            )
        self._active = max(self._keys)

    def _load_keys(self) -> dict[int, bytes]:
        out: dict[int, bytes] = {}
        for k, v in os.environ.items():
            if not k.startswith(self.ENV_PREFIX):
                continue
            try:
                ver = int(k[len(self.ENV_PREFIX):])
            except ValueError:
                continue
            raw = bytes.fromhex(v)
            if len(raw) != 32:
                raise ValueError(f"{k}: expected 32-byte hex (64 chars), got {len(raw)} bytes")
            out[ver] = raw
        return out

    def active_key_version(self) -> int:
        return self._active

    def encrypt(self, plaintext: bytes) -> tuple[bytes, int]:
        nonce = secrets.token_bytes(NONCE_BYTES)
        ct = AESGCM(self._keys[self._active]).encrypt(nonce, plaintext, None)
        return (nonce + ct), self._active

    def decrypt(self, ciphertext: bytes, key_version: int) -> bytes:
        if key_version not in self._keys:
            raise KeyError(f"vault key v{key_version} not loaded — check env vars")
        nonce, ct = ciphertext[:NONCE_BYTES], ciphertext[NONCE_BYTES:]
        return AESGCM(self._keys[key_version]).decrypt(nonce, ct, None)


# ── Vault facade — what call sites use ────────────────────────────────

class Vault:
    def __init__(self, backend: VaultBackend) -> None:
        self.backend = backend

    def put(self, subject_id: UUID | str, field_name: str, plaintext: str) -> UUID:
        ct, key_ver = self.backend.encrypt(plaintext.encode("utf-8"))
        with cursor() as cur:
            cur.execute(
                """
                INSERT INTO vault.encrypted_blob
                  (subject_id, field_name, ciphertext, key_version)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (subject_id, field_name) DO UPDATE
                SET ciphertext  = EXCLUDED.ciphertext,
                    key_version = EXCLUDED.key_version,
                    updated_at  = now()
                RETURNING vault_id
                """,
                (str(subject_id), field_name, ct, key_ver),
            )
            return cur.fetchone()["vault_id"]

    def get(self, subject_id: UUID | str, field_name: str) -> str | None:
        with cursor() as cur:
            cur.execute(
                "SELECT ciphertext, key_version FROM vault.encrypted_blob "
                "WHERE subject_id = %s AND field_name = %s",
                (str(subject_id), field_name),
            )
            row = cur.fetchone()
        if not row:
            return None
        return self.backend.decrypt(bytes(row["ciphertext"]), row["key_version"]).decode("utf-8")

    def delete(self, subject_id: UUID | str, field_name: str) -> bool:
        with cursor() as cur:
            cur.execute(
                "DELETE FROM vault.encrypted_blob "
                "WHERE subject_id = %s AND field_name = %s",
                (str(subject_id), field_name),
            )
            return cur.rowcount > 0


def _build_default() -> Vault:
    """Default vault binding. Lazy so importing this module never fails on
    misconfigured env (tests can swap the backend before first use)."""
    return Vault(LocalAESGCMBackend())


# Lazy singleton — first access triggers backend init
_vault_cache: Vault | None = None


def default_vault() -> Vault:
    """Module-level vault accessor. Initialises on first call."""
    global _vault_cache
    if _vault_cache is None:
        _vault_cache = _build_default()
    return _vault_cache


def reset_for_test() -> None:
    """Test hook — clears the cached vault so backend env changes take effect."""
    global _vault_cache
    _vault_cache = None


# Register the active key into vault.key_registry so audits can verify
# that prod is using the key version they think it is. Idempotent.
def register_active_key() -> dict:
    backend = LocalAESGCMBackend()
    ver = backend.active_key_version()
    raw = backend._keys[ver]
    fingerprint = hashlib.sha256(raw).hexdigest()
    with cursor() as cur:
        cur.execute(
            """
            INSERT INTO vault.key_registry (key_version, algorithm, fingerprint, status)
            VALUES (%s, 'AES-256-GCM', %s, 'active')
            ON CONFLICT (key_version) DO UPDATE
            SET fingerprint = EXCLUDED.fingerprint
            RETURNING key_version, algorithm, fingerprint, status
            """,
            (ver, fingerprint),
        )
        return dict(cur.fetchone())
