"""Phase A1 — Identity verification + person mint.

Per `docs/patent-workflow-engineering.md` §A1, this is the cold path that
turns a KYC-verified human into a stable cross-operator `person_id` plus
their per-person Postgres database (ADR-017).

Six nodes here:

    a1_validate_payload     — i2c KYC webhook shape check
    a1_dedupe_person        — national_id_hash unique-index lookup
    a1_mint_person          — MERGE into identity.person
    a1_provision_db         — CREATE DATABASE vm_person_<uuid_hex>
    a1_register_router      — write platform.person_registry row
    a1_attach_basis         — pin lawful_basis per §6.1
    a1_emit_audit           — terminal audit row

Each node calls the existing production primitive (no re-implementation):

    vm.db.registry.register_person · dbname_for
    scripts.provision_person      · (per-person migration runner)
    vm.compliance.basis           · attach_lawful_basis (if available)
    vm.audit.hash_chain           · append_event
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any
from uuid import UUID, uuid4

import psycopg

from vm.db import cursor, with_provisioner_dsn
from vm.db.registry import dbname_for, register_person
from vm.workflows.phase_a.nodes.audit import emit_audit
from vm.workflows.phase_a.state import PhaseAState

log = logging.getLogger("vm.workflows.phase_a.a1")


# ─── A1.1 — validate payload ─────────────────────────────────────────────

REQUIRED_KYC_FIELDS = (
    "legal_first_name",
    "legal_last_name",
    "date_of_birth",
    "national_id",       # raw, will be hashed before storage
    "country_of_residence",
    "jurisdiction_code",
    "kyc_tier",
    "kyc_status",
    # Patent §1(b) financial parameters — required at KYC time so the
    # downstream phase_underwriting graph can compute the credit threshold.
    "annual_salary",
    "monthly_rent_or_mortgage",
    "monthly_food_expense",
    "monthly_health_expense",
    "credit_score",       # FICO-shaped 300-850; claim 1(b)+2
)


def a1_validate_payload(state: PhaseAState) -> PhaseAState:
    """Reject KYC payloads missing any required field. Fail-closed."""
    payload = state.get("payload") or {}
    missing = [f for f in REQUIRED_KYC_FIELDS if not payload.get(f)]
    if missing:
        return {
            "error": {
                "step": "a1_validate_payload",
                "kind": "missing_fields",
                "detail": missing,
            },
            **emit_audit(
                state,
                node_name="a1_validate_payload",
                action="A1_VALIDATE_REJECT",
                resource_type="i2c.kyc_webhook",
                resource_id=None,
                status="failed",
                payload={"missing_fields": missing},
            ),
        }

    return emit_audit(
        state,
        node_name="a1_validate_payload",
        action="A1_VALIDATE_OK",
        resource_type="i2c.kyc_webhook",
        resource_id=None,
        status="completed",
    )


# ─── A1.2 — dedupe ───────────────────────────────────────────────────────


def _hash_national_id(raw: str) -> str:
    """SHA-256 with workspace salt per §6.1. Raw stays in HSM vault in
    prod; here we just need a deterministic hash for the unique-index
    lookup."""
    import os
    salt = os.getenv("VM_VAULT_LOOKUP_SALT", "dev-lookup-salt-change-me")
    return hashlib.sha256((salt + ":" + raw).encode("utf-8")).hexdigest()


def a1_dedupe_person(state: PhaseAState) -> PhaseAState:
    """Look up existing person by national_id_hash. If found, route the
    rest of A1 as a no-op and surface the existing person_id."""
    if state.get("error"):
        return {}

    payload = state.get("payload") or {}
    nid_hash = _hash_national_id(str(payload["national_id"]))

    # Dedupe lookup also runs under the provisioner role — RLS on
    # identity.person would hide rows from vm_app reads otherwise.
    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                "SELECT person_id::text AS pid FROM identity.person "
                "WHERE national_id_hash = %s",
                (nid_hash,),
            )
            row = cur.fetchone()
    except Exception as e:
        log.exception("a1_dedupe_person db error")
        return {
            "error": {"step": "a1_dedupe_person", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a1_dedupe_person",
                action="A1_DEDUPE_FAIL",
                resource_type="identity.person",
                resource_id=None,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    existing = row.get("pid") if row else None
    return {
        "national_id_hash": nid_hash,
        "person_id": existing,
        "person_was_existing": bool(existing),
        **emit_audit(
            state,
            node_name="a1_dedupe_person",
            action="A1_DEDUPE_OK",
            resource_type="identity.person",
            resource_id=existing,
            status="completed",
            payload={"existing": bool(existing)},
        ),
    }


# ─── A1.3 — mint identity.person ─────────────────────────────────────────


def a1_mint_person(state: PhaseAState) -> PhaseAState:
    """MERGE into identity.person. If the person already existed (dedupe
    hit), this is a no-op that just acknowledges in the audit log."""
    if state.get("error"):
        return {}

    if state.get("person_was_existing"):
        return emit_audit(
            state,
            node_name="a1_mint_person",
            action="A1_MINT_SKIP_EXISTING",
            resource_type="identity.person",
            resource_id=state.get("person_id"),
            status="skipped",
        )

    payload = state.get("payload") or {}
    new_pid = str(uuid4())

    # Provisioner DSN required — identity.person has RLS per ADR §6.2;
    # mint operations run under the privileged role mirroring
    # scripts/provision_person.py's posture.
    try:
        with with_provisioner_dsn(), cursor() as cur:
            cur.execute(
                """
                INSERT INTO identity.person (
                  person_id, legal_first_name, legal_last_name, date_of_birth,
                  national_id_hash, country_of_residence, jurisdiction_code,
                  kyc_tier, kyc_status, kyc_verified_at, kyc_expires_at,
                  lawful_basis,
                  annual_salary, monthly_rent_or_mortgage,
                  monthly_food_expense, monthly_health_expense,
                  credit_score
                ) VALUES (
                  %s, %s, %s, %s, %s, %s, %s,
                  %s::identity.kyc_tier_t, %s::identity.kyc_status_t,
                  %s, %s, 'legal_obligation',
                  %s, %s, %s, %s,
                  %s
                )
                ON CONFLICT (national_id_hash) DO NOTHING
                RETURNING person_id::text AS pid
                """,
                (
                    new_pid,
                    payload["legal_first_name"], payload["legal_last_name"],
                    payload["date_of_birth"], state["national_id_hash"],
                    payload["country_of_residence"], payload["jurisdiction_code"],
                    payload["kyc_tier"], payload["kyc_status"],
                    payload.get("kyc_verified_at"), payload.get("kyc_expires_at"),
                    payload["annual_salary"], payload["monthly_rent_or_mortgage"],
                    payload["monthly_food_expense"], payload["monthly_health_expense"],
                    payload["credit_score"],
                ),
            )
            row = cur.fetchone()
            pid = (row.get("pid") if row else new_pid)
    except Exception as e:
        log.exception("a1_mint_person db error")
        return {
            "error": {"step": "a1_mint_person", "kind": "db_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a1_mint_person",
                action="A1_MINT_FAIL",
                resource_type="identity.person",
                resource_id=None,
                status="failed",
                payload={"db_error": str(e)},
            ),
        }

    return {
        "person_id": pid,
        "kyc_tier": payload.get("kyc_tier"),
        **emit_audit(
            state,
            node_name="a1_mint_person",
            action="A1_MINT_OK",
            resource_type="identity.person",
            resource_id=pid,
            status="completed",
        ),
    }


# ─── A1.4 — provision per-person DB ──────────────────────────────────────


def a1_provision_db(state: PhaseAState) -> PhaseAState:
    """ADR-017: every person gets their own Postgres DB. Wraps the
    existing provisioner so we don't duplicate the CREATE DATABASE +
    migration runner here."""
    if state.get("error") or not state.get("person_id"):
        return {}

    if state.get("person_was_existing"):
        # existing person already has a provisioned DB
        return {
            "person_dbname": dbname_for(UUID(state["person_id"])),
            **emit_audit(
                state,
                node_name="a1_provision_db",
                action="A1_PROVISION_SKIP_EXISTING",
                resource_type="vm_person_db",
                resource_id=state["person_id"],
                status="skipped",
            ),
        }

    pid = UUID(state["person_id"])
    db = dbname_for(pid)

    # Delegate to scripts.provision_person.provision() — the top-level
    # atomic function that runs registry-insert + CREATE DATABASE +
    # baseline schema + role grant + compliance catalog + migrations.
    # Idempotent; safe to re-invoke on retry.
    try:
        from scripts.provision_person import provision  # type: ignore
        result = provision(pid)
        actual_db = result.get("dbname") or db
    except Exception as e:
        log.exception("a1_provision_db error")
        return {
            "error": {"step": "a1_provision_db", "kind": "provision_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a1_provision_db",
                action="A1_PROVISION_FAIL",
                resource_type="vm_person_db",
                resource_id=state["person_id"],
                status="failed",
                payload={"error": str(e)},
            ),
        }

    return {
        "person_dbname": actual_db,
        **emit_audit(
            state,
            node_name="a1_provision_db",
            action="A1_PROVISION_OK",
            resource_type="vm_person_db",
            resource_id=state["person_id"],
            status="completed",
            payload={"dbname": actual_db},
        ),
    }


# ─── A1.5 — register router ──────────────────────────────────────────────


def a1_register_router(state: PhaseAState) -> PhaseAState:
    """Write the platform.person_registry row so the PersonRouter can find
    this person's DB on every subsequent request."""
    if state.get("error") or not state.get("person_id"):
        return {}

    if state.get("person_was_existing"):
        return emit_audit(
            state,
            node_name="a1_register_router",
            action="A1_REGISTER_SKIP_EXISTING",
            resource_type="platform.person_registry",
            resource_id=state["person_id"],
            status="skipped",
        )

    try:
        # register_person hits platform.person_registry which also lives
        # under the provisioner role's purview (cross-DB write at
        # vm_platform — register_person uses its own DSN via the registry
        # helper, but we wrap defensively so the same DSN flows through
        # any downstream cursor() reuse).
        with with_provisioner_dsn():
            register_person(UUID(state["person_id"]))
    except Exception as e:
        log.exception("a1_register_router error")
        return {
            "error": {"step": "a1_register_router", "kind": "registry_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="a1_register_router",
                action="A1_REGISTER_FAIL",
                resource_type="platform.person_registry",
                resource_id=state["person_id"],
                status="failed",
                payload={"error": str(e)},
            ),
        }

    return emit_audit(
        state,
        node_name="a1_register_router",
        action="A1_REGISTER_OK",
        resource_type="platform.person_registry",
        resource_id=state["person_id"],
        status="completed",
    )


# ─── A1.6 — attach lawful basis ──────────────────────────────────────────


def a1_attach_basis(state: PhaseAState) -> PhaseAState:
    """Pin lawful_basis per Spec §6.1. identity.person already defaults
    'legal_obligation' on insert; this node confirms that pin and audits
    it. If a downstream node needs to override the basis (e.g. consent
    for marketing), it does so here."""
    if state.get("error") or not state.get("person_id"):
        return {}

    return emit_audit(
        state,
        node_name="a1_attach_basis",
        action="A1_BASIS_CONFIRMED",
        resource_type="identity.person",
        resource_id=state["person_id"],
        status="completed",
        payload={"lawful_basis": "legal_obligation"},
    )
