"""Shared Phase D primitives: binding resolution + HMAC signing + delivery.

Three operations every D-* event uses:

    resolve_bindings_for_person(person_id)        → D1, D2
    resolve_binding_by_id(binding_id)             → D3
    resolve_all_active_bindings()                 → D4
    sign_webhook_payload(payload, secret_id)      → all
    deliver_webhook(url, headers, body)           → all (gated by VM_PHASE_D_LIVE)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any

from vm.db import cursor, with_provisioner_dsn

log = logging.getLogger("vm.workflows.phase_d.common")


# ─── Binding resolution ──────────────────────────────────────────────────


def resolve_bindings_for_person(person_id: str) -> list[dict[str, Any]]:
    """Active bindings + operator endpoint info for one person.

    Cross-DB read: bindings live in vm_platform per ADR-017. The
    provisioner DSN is the safe default because it pierces RLS and
    works in both dev (single-DB) and prod (split) topologies.
    """
    out: list[dict[str, Any]] = []
    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                """
                SELECT b.binding_id::text AS binding_id,
                       b.operator_id::text AS operator_id,
                       b.scopes,
                       o.operator_name,
                       o.api_endpoint,
                       o.webhook_secret_id::text AS webhook_secret_id
                FROM platform.binding b
                JOIN platform.operator o ON o.operator_id = b.operator_id
                WHERE b.person_id = %s
                  AND b.status = 'active'
                """,
                (person_id,),
            )
            out = [dict(r) for r in (cur.fetchall() or [])]
    except Exception as e:
        log.warning("resolve_bindings_for_person error: %s", e)
    return out


def resolve_binding_by_id(binding_id: str) -> dict[str, Any] | None:
    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                """
                SELECT b.binding_id::text AS binding_id,
                       b.operator_id::text AS operator_id,
                       b.person_id::text AS person_id,
                       b.scopes,
                       o.operator_name,
                       o.api_endpoint,
                       o.webhook_secret_id::text AS webhook_secret_id
                FROM platform.binding b
                JOIN platform.operator o ON o.operator_id = b.operator_id
                WHERE b.binding_id = %s
                """,
                (binding_id,),
            )
            row = cur.fetchone()
            return dict(row) if row else None
    except Exception as e:
        log.warning("resolve_binding_by_id error: %s", e)
        return None


def resolve_all_active_bindings() -> list[dict[str, Any]]:
    """All currently-active bindings — D4 (deny-list propagation) fans out
    to every operator's deny-list cache."""
    out: list[dict[str, Any]] = []
    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                """
                SELECT b.binding_id::text AS binding_id,
                       b.operator_id::text AS operator_id,
                       b.person_id::text AS person_id,
                       o.operator_name,
                       o.api_endpoint,
                       o.webhook_secret_id::text AS webhook_secret_id
                FROM platform.binding b
                JOIN platform.operator o ON o.operator_id = b.operator_id
                WHERE b.status = 'active'
                  AND o.status = 'active'
                """,
            )
            out = [dict(r) for r in (cur.fetchall() or [])]
    except Exception as e:
        log.warning("resolve_all_active_bindings error: %s", e)
    return out


# ─── HMAC signing ────────────────────────────────────────────────────────


def sign_webhook_payload(body: bytes, secret_id: str | None) -> dict[str, str]:
    """Produce the HMAC headers for an outbound webhook.

    Real prod looks up the secret from vault.webhook_secret by secret_id.
    For Phase D's demo posture we use a deterministic test secret from
    env so the payloads are reproducible — operator-side verification
    won't succeed without the real secret, which is fine for a graph
    that doesn't actually post in stub mode.
    """
    ts = str(int(time.time()))
    secret_value = (
        os.getenv("VM_PHASE_D_SHARED_SECRET")
        or f"demo-secret-{secret_id or 'fallback'}"
    ).encode()
    signed = hmac.new(secret_value, ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {
        "x-vm-timestamp": ts,
        "x-vm-signature": f"v1={signed}",
        "x-vm-secret-id": secret_id or "fallback",
        "content-type":   "application/json",
    }


# ─── Webhook delivery ────────────────────────────────────────────────────


PHASE_D_LIVE = os.getenv("VM_PHASE_D_LIVE", "0") not in ("0", "false", "")


def deliver_webhook(url: str | None, headers: dict[str, str], body: bytes,
                    timeout: float = 5.0) -> dict[str, Any]:
    """Attempt an outbound POST. Behavior depends on VM_PHASE_D_LIVE:

      VM_PHASE_D_LIVE=1 → real urllib.request POST with timeout
      otherwise          → stub mode; returns 'stubbed' status without firing

    The stub mode is the default for demos so synthetic operators don't
    cause connection timeouts on every webhook. Graph topology is
    identical either way.
    """
    if not url:
        return {"status": "no_endpoint", "http_status": None, "detail":
                "operator has no api_endpoint configured"}
    if not PHASE_D_LIVE:
        return {"status": "stubbed", "http_status": None, "detail":
                "VM_PHASE_D_LIVE=0 — graph executed without firing HTTP"}

    import urllib.request
    import urllib.error
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"status": "delivered", "http_status": resp.status, "detail": ""}
    except urllib.error.HTTPError as e:
        return {"status": "http_error", "http_status": e.code, "detail": str(e)}
    except Exception as e:
        return {"status": "transport_error", "http_status": None, "detail": str(e)}
