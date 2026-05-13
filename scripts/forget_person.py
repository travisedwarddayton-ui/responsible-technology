"""Right-to-be-forgotten primitive (ADR-017 + arch §9.3 + VM brief §6.6).

`DROP DATABASE vm_person_<uuid>` is the load-bearing claim of ADR-017:
erasure is a single atomic SQL statement, kernel-level, no fragments.
This script wraps it with the registry bookkeeping so the router stops
issuing connections to a forgotten person BEFORE the drop, not after.

Sequence:

    1. `registry.mark_deleted(person_id)`
       → status='deleted', deleted_at=now().
       Registry write commits first. From here on the PersonRouter
       refuses to resolve the person — even if the DROP DATABASE
       below fails, no live request can hit the per-person DB.

    2. Terminate any open backends on `vm_person_<uuid>` so the DROP
       isn't blocked by an idle connection (especially the router's
       own pooled connection — we route to the platform DB here to
       avoid using ourselves).

    3. `DROP DATABASE vm_person_<uuid>` against the cluster.
       Atomic, terminal, no fragments.

Idempotency:

    - Re-running on an already-forgotten person_id is a no-op:
      mark_deleted returns False, DROP DATABASE IF EXISTS no-ops.
    - If step 1 succeeds but step 3 fails, the next invocation
      retries the DROP. Forward progress is monotonic.

Requires Postgres SUPERUSER (or the database owner) for DROP DATABASE.
Per ADR-017, the runtime `vm_app` role does NOT have this privilege —
provisioning + forgetting run via a separate operator role.

Usage:
    python -m scripts.forget_person <person_id_uuid>
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from uuid import UUID

import psycopg

from vm.db.registry import (
    dbname_for,
    get_person_dbname,
    is_valid_dbname,
    mark_deleted,
)

log = logging.getLogger("vm.forget_person")

# DROP DATABASE requires SUPERUSER (or owner privilege). Same role
# as provisioning; see scripts/provision_person.py.
PROVISIONER_DSN = os.getenv(
    "VM_PROVISIONER_DATABASE_URL",
    "postgresql://vm:vm@127.0.0.1:5432/postgres",
)


def _db_exists(dbname: str) -> bool:
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
        return cur.fetchone() is not None


def _terminate_backends(dbname: str) -> int:
    """Kill any sessions holding connections to `dbname`. Returns the
    count of backends terminated. Required because DROP DATABASE will
    fail if any backend is connected — pg_terminate_backend is the
    standard pre-step."""
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )
        rows = cur.fetchall()
        return len(rows)


def _drop_database(dbname: str) -> bool:
    """Run `DROP DATABASE IF EXISTS <dbname>`. Returns True iff the
    database existed at call time (so the caller can audit which
    invocations actually shed bytes vs. were no-ops)."""
    if not is_valid_dbname(dbname):
        raise ValueError(
            f"refusing to DROP DATABASE on dbname {dbname!r}: does not "
            "match the vm_person_<32_hex> shape (defence-in-depth)."
        )
    pre_existed = _db_exists(dbname)
    if not pre_existed:
        log.info("%s: not present, DROP is a no-op", dbname)
        return False
    _terminate_backends(dbname)
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {dbname}")
    log.info("%s: dropped", dbname)
    return True


def forget(person_id: UUID | str) -> dict:
    """Forget `person_id`. Idempotent. Returns
    `{person_id, dbname, registry_flipped, db_dropped}`."""
    if isinstance(person_id, str):
        person_id = UUID(person_id)

    # The dbname is deterministic from person_id, so we compute it
    # ourselves rather than trust the registry — that way a partial
    # right-to-delete (registry flipped, DROP failed) can still find
    # the DB to drop on the next invocation.
    target_dbname = dbname_for(person_id)

    # If the person is still active, the router will return its dbname.
    # That's fine — we drop based on the deterministic name regardless.
    _ = get_person_dbname(person_id)

    # 1 ── Flip the registry. Idempotent; raises if person unknown.
    registry_flipped = mark_deleted(person_id)

    # 2+3 ── Terminate + drop
    db_dropped = _drop_database(target_dbname)

    return {
        "person_id":        str(person_id),
        "dbname":           target_dbname,
        "registry_flipped": registry_flipped,
        "db_dropped":       db_dropped,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="vm.forget_person")
    p.add_argument("person_id", help="UUID of the Person to forget")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    args = _parse_args(argv)
    summary = forget(UUID(args.person_id))
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
