"""B4 — DB scope resolution (PersonRouter).

Resolves `person_id` → `vm_person_<uuid_hex>` database name + DSN. The
Governor's reads then run under `scoped_dsn(person_dsn)` so RLS GUCs
apply per-person. This node only PRODUCES the dsn string; entering the
scoped_dsn context manager is the caller's job (e.g. the meta-graph or
the i2c handler).
"""

from __future__ import annotations

import logging
import os
from uuid import UUID

from vm.workflows.phase_b_prelude.nodes.audit import emit_audit
from vm.workflows.phase_b_prelude.state import PhaseBPreludeState

log = logging.getLogger("vm.workflows.phase_b_prelude.b4")


def _build_person_dsn(dbname: str) -> str:
    """Re-write VM_DATABASE_URL's path component to point at dbname.

    Mirrors what the production handler does at `_build_person_dsn` —
    same shape, kept local so this node doesn't pull in handler-only
    imports."""
    from urllib.parse import urlparse, urlunparse
    base = os.getenv("VM_DATABASE_URL", "postgresql://vm_app:vm_app@postgres:5432/vm")
    u = urlparse(base)
    return urlunparse(u._replace(path="/" + dbname.lstrip("/")))


def b4_db_scope(state: PhaseBPreludeState) -> PhaseBPreludeState:
    if state.get("error") or state.get("is_replay"):
        return {}

    pid = state.get("person_id")
    if not pid:
        return {
            "error": {"step": "b4_db_scope", "kind": "missing_person_id", "detail": ""},
            **emit_audit(
                state,
                node_name="b4_db_scope",
                action="B4_DB_SCOPE_FAIL",
                resource_type="vm_person_db",
                resource_id=None,
                status="failed",
                payload={"reason": "missing_person_id"},
            ),
        }

    try:
        from vm.db.registry import dbname_for, is_valid_dbname  # type: ignore
        dbname = dbname_for(UUID(pid))
        if not is_valid_dbname(dbname):
            raise ValueError(f"derived dbname not valid: {dbname}")
        person_dsn = _build_person_dsn(dbname)
    except Exception as e:
        log.exception("b4_db_scope error")
        return {
            "error": {"step": "b4_db_scope", "kind": "scope_error", "detail": str(e)},
            **emit_audit(
                state,
                node_name="b4_db_scope",
                action="B4_DB_SCOPE_ERROR",
                resource_type="vm_person_db",
                resource_id=pid,
                status="failed",
                payload={"error": str(e)},
            ),
        }

    return {
        "person_dbname": dbname,
        "person_dsn":    person_dsn,
        **emit_audit(
            state,
            node_name="b4_db_scope",
            action="B4_DB_SCOPE_OK",
            resource_type="vm_person_db",
            resource_id=pid,
            status="completed",
            payload={"dbname": dbname},
        ),
    }
