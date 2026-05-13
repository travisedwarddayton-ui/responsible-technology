"""platform.person_registry — the person_id → dbname map.

Single source of truth for the PersonRouter (ADR-017). Lives in
`vm_platform.platform.person_registry` (one row per Person ever
provisioned).

Right-to-delete protocol (per ADR-017 + arch §9.3):

    1. caller invokes `mark_deleted(person_id)`
         → status='deleted', deleted_at=now()
       Registry write commits BEFORE the DROP DATABASE so a
       partial right-to-delete (registry flipped, DROP failed)
       leaves the router refusing connections to that person —
       no leaked data via stale router cache.

    2. caller (with elevated privileges) issues
         DROP DATABASE vm_person_<uuid>
       Atomic, terminal, no fragments.

    3. partial-failure recovery: re-running `forget_person.py`
       is idempotent because mark_deleted is idempotent and
       DROP DATABASE IF EXISTS is a no-op on missing.

The registry stores the database NAME (vm_person_<32_hex>), not a
DSN — the DSN is constructed from VM_PLATFORM_DB_DSN_TEMPLATE at
the router. This way credentials never live in the registry.

Per ADR-017's purpose-binding-via-topology claim: every read against
platform.person_registry IS a cross-person read by design (it's the
routing table). The vm_app role gets SELECT/INSERT/UPDATE on it but
DELETE is reserved — historical rows survive even after the per-person
database is dropped, so audit can answer "did we ever provision a DB
for this person_id and when?".
"""

from __future__ import annotations

import logging
import os
import re
from contextlib import contextmanager
from typing import Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger("vm.db.registry")

# vm_platform is a separate database; the registry is one of its tables.
# Defaulting to the container-local connection keeps tests + the
# bootstrap script honest without pulling secrets in.
PLATFORM_DSN = os.getenv(
    "VM_PLATFORM_DATABASE_URL",
    "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
)

# vm_person_<32_hex> — uuid-without-hyphens. Postgres bare identifiers
# don't allow hyphens, so we always strip them at provision time.
DBNAME_RE = re.compile(r"^vm_person_[0-9a-f]{32}$")


def dbname_for(person_id: UUID | str) -> str:
    """Deterministic dbname for a person. `vm_person_<32_hex>`."""
    if isinstance(person_id, str):
        person_id = UUID(person_id)
    return f"vm_person_{person_id.hex}"


@contextmanager
def _platform_conn(dsn: str | None = None) -> Iterator[psycopg.Connection]:
    """Connection to vm_platform. Transaction commits on clean exit."""
    with psycopg.connect(dsn or PLATFORM_DSN, row_factory=dict_row,
                         autocommit=False) as c:
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


def register_person(
    person_id: UUID | str,
    *,
    dsn: str | None = None,
) -> str:
    """Insert a `(person_id, dbname=…, status='active')` row.

    Idempotent: re-registering the same active person_id is a no-op and
    returns the existing dbname. Re-registering a `status='deleted'`
    person_id raises ValueError — the right-to-delete contract is final;
    a new Person should get a new person_id.
    """
    if isinstance(person_id, str):
        person_id = UUID(person_id)
    target_dbname = dbname_for(person_id)

    with _platform_conn(dsn) as c, c.cursor() as cur:
        cur.execute(
            "SELECT dbname, status FROM platform.person_registry "
            "WHERE person_id = %s FOR UPDATE",
            (str(person_id),),
        )
        existing = cur.fetchone()
        if existing:
            if existing["status"] == "deleted":
                raise ValueError(
                    f"person_id {person_id} was previously forgotten "
                    "(status=deleted); re-using a forgotten person_id is "
                    "not allowed — issue a new person_id instead."
                )
            return existing["dbname"]

        cur.execute(
            "INSERT INTO platform.person_registry (person_id, dbname) "
            "VALUES (%s, %s)",
            (str(person_id), target_dbname),
        )
    return target_dbname


def get_person_dbname(
    person_id: UUID | str,
    *,
    dsn: str | None = None,
) -> str | None:
    """Look up an ACTIVE person's dbname. Returns None if absent or deleted.

    Deliberately does not return the dbname for a deleted person — the
    router uses None to refuse a connection, which is the correct
    behaviour post-right-to-delete.
    """
    if isinstance(person_id, str):
        person_id = UUID(person_id)
    with _platform_conn(dsn) as c, c.cursor() as cur:
        cur.execute(
            "SELECT dbname FROM platform.person_registry "
            "WHERE person_id = %s AND status = 'active'",
            (str(person_id),),
        )
        row = cur.fetchone()
        return row["dbname"] if row else None


def mark_deleted(
    person_id: UUID | str,
    *,
    dsn: str | None = None,
) -> bool:
    """Flip status to 'deleted' and stamp deleted_at. Returns True if a
    transition happened, False if the row was already deleted (idempotent).

    Raises ValueError if the person_id is unknown — there is no honest
    interpretation of "forget someone we never knew" and silent success
    would mask a routing bug.
    """
    if isinstance(person_id, str):
        person_id = UUID(person_id)
    with _platform_conn(dsn) as c, c.cursor() as cur:
        cur.execute(
            "SELECT status FROM platform.person_registry "
            "WHERE person_id = %s FOR UPDATE",
            (str(person_id),),
        )
        row = cur.fetchone()
        if row is None:
            raise ValueError(
                f"person_id {person_id} is not registered; "
                "nothing to forget."
            )
        if row["status"] == "deleted":
            return False
        cur.execute(
            "UPDATE platform.person_registry "
            "SET status = 'deleted', deleted_at = now() "
            "WHERE person_id = %s",
            (str(person_id),),
        )
        return True


def list_active(*, dsn: str | None = None) -> list[dict]:
    """All currently-active (person_id, dbname) rows. Used by the
    per-person migration fan-out runner (commit 9) and by the
    test-suite teardown to find leftover provisioned DBs."""
    with _platform_conn(dsn) as c, c.cursor() as cur:
        cur.execute(
            "SELECT person_id, dbname, provisioned_at "
            "FROM platform.person_registry "
            "WHERE status = 'active' "
            "ORDER BY provisioned_at ASC"
        )
        return [dict(r) for r in cur.fetchall()]


def is_valid_dbname(name: str) -> bool:
    """Defence-in-depth — the dbname must match the documented shape
    before any caller string-interpolates it into a `CREATE/DROP DATABASE`
    statement. Identifier quoting is NOT a substitute for this check."""
    return bool(DBNAME_RE.match(name))
