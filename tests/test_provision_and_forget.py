"""ADR-017 — end-to-end provision + forget primitives.

The load-bearing claim of ADR-017 is "right-to-delete is one atomic
SQL statement". This test suite verifies that claim against the real
Postgres cluster inside the container:

    provision(person_id):
      → registry row written, status=active
      → vm_person_<hex> database exists
      → person-scoped migrations applied (001/002/003 land
        their tables in the new DB)

    forget(person_id):
      → registry row status=deleted, deleted_at stamped
      → vm_person_<hex> database GONE (zero rows from pg_database)
      → re-running forget is a no-op
      → router refuses connections to that person_id

The container's runtime user (vm_app) does NOT have CREATEDB; the
provisioner DSN uses the `vm` SUPERUSER role per the in-container
trust posture. This matches what we'll deploy in production via a
separate elevated role.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from typing import Iterator

import psycopg
import pytest
from psycopg.rows import dict_row

PROVISIONER_DSN = os.getenv(
    "VM_PROVISIONER_DATABASE_URL",
    "postgresql://vm:vm@127.0.0.1:5432/postgres",
)
SU_PLATFORM_DSN = os.getenv(
    "VM_TEST_SUPERUSER_PLATFORM_DSN",
    "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
)


@contextmanager
def _provisioner_cursor() -> Iterator[psycopg.Cursor]:
    """Autocommit cursor against the provisioner DSN for raw pg_database
    inspection + manual cleanup."""
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        yield cur


def _db_exists(dbname: str) -> bool:
    with _provisioner_cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
        return cur.fetchone() is not None


@pytest.fixture
def ephemeral_person_id() -> Iterator[uuid.UUID]:
    """A person_id whose registry row + per-person DB are scrubbed in
    teardown so re-running the suite doesn't leak state across runs."""
    from vm.db.registry import dbname_for
    pid = uuid.uuid4()
    target_dbname = dbname_for(pid)
    try:
        yield pid
    finally:
        # Best-effort teardown — drop the DB if it exists, delete the
        # registry row. Both are idempotent.
        with _provisioner_cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (target_dbname,),
            )
            cur.execute(f"DROP DATABASE IF EXISTS {target_dbname}")
        with psycopg.connect(SU_PLATFORM_DSN, autocommit=False) as c, c.cursor() as cur:
            cur.execute(
                "DELETE FROM platform.person_registry WHERE person_id = %s",
                (str(pid),),
            )
            c.commit()


# ── Provision ──────────────────────────────────────────────────────────


def test_provision_creates_database_and_registry_row(ephemeral_person_id) -> None:
    from scripts.provision_person import provision
    summary = provision(ephemeral_person_id)
    assert summary["created"] is True
    assert summary["dbname"] == f"vm_person_{ephemeral_person_id.hex}"
    assert _db_exists(summary["dbname"])

    # Registry row landed and is active
    from vm.db.registry import get_person_dbname
    assert get_person_dbname(ephemeral_person_id) == summary["dbname"]


def test_provision_applies_person_migrations(ephemeral_person_id) -> None:
    """The new vm_person_<uuid> DB should have the per-person migrations
    (001-003) recorded in its OWN vm_meta.migrations_applied ledger —
    not the legacy vm DB's ledger."""
    from scripts.provision_person import provision
    summary = provision(ephemeral_person_id)
    assert summary["migrations_applied"], (
        "person-scoped migrations should have been applied to the fresh DB; "
        f"got {summary['migrations_applied']!r}"
    )

    # Verify the migrations ledger is INSIDE the new per-person DB
    person_dsn = f"postgresql://vm:vm@127.0.0.1:5432/{summary['dbname']}"
    with psycopg.connect(person_dsn, row_factory=dict_row) as c, c.cursor() as cur:
        cur.execute(
            "SELECT filename FROM vm_meta.migrations_applied ORDER BY filename"
        )
        rows = [r["filename"] for r in cur.fetchall()]
    # 001/002/003 are person-scoped per manifest.yaml
    assert "001_decisions_replay.sql" in rows
    assert "002_grant_decisions_replay.sql" in rows
    assert "003_authorise_divergence.sql" in rows
    # 004 is platform-scoped — MUST NOT have been applied here
    assert "004_person_registry.sql" not in rows, (
        "platform migration leaked into per-person DB — manifest filter broken"
    )


def test_provision_is_idempotent(ephemeral_person_id) -> None:
    """Second provision on the same id is a no-op (dbname still exists,
    migrations all recorded). `created` flips to False."""
    from scripts.provision_person import provision
    first  = provision(ephemeral_person_id)
    second = provision(ephemeral_person_id)
    assert first["dbname"] == second["dbname"]
    assert first["created"] is True
    assert second["created"] is False
    # Migrations already applied → second pass applies none
    assert second["migrations_applied"] == []


# ── Forget — the load-bearing right-to-delete primitive ────────────────


def test_forget_drops_database_and_flips_registry(ephemeral_person_id) -> None:
    """After forget(): the per-person DB is gone AND the registry row
    is marked deleted. This is the ADR-017 claim, end-to-end."""
    from scripts.forget_person import forget
    from scripts.provision_person import provision
    summary = provision(ephemeral_person_id)
    assert _db_exists(summary["dbname"])

    out = forget(ephemeral_person_id)
    assert out["registry_flipped"] is True
    assert out["db_dropped"] is True
    assert not _db_exists(summary["dbname"]), (
        "DROP DATABASE did not take effect — ADR-017 primitive broken"
    )

    # Registry row exists but is now hidden from the active lookup
    from vm.db.registry import get_person_dbname
    assert get_person_dbname(ephemeral_person_id) is None


def test_forget_is_idempotent(ephemeral_person_id) -> None:
    """Re-running forget on an already-forgotten person is a no-op.
    Both flags flip to False the second time."""
    from scripts.forget_person import forget
    from scripts.provision_person import provision
    provision(ephemeral_person_id)
    first  = forget(ephemeral_person_id)
    second = forget(ephemeral_person_id)
    assert first["registry_flipped"]  is True
    assert first["db_dropped"]        is True
    assert second["registry_flipped"] is False
    assert second["db_dropped"]       is False


def test_router_refuses_after_forget(ephemeral_person_id) -> None:
    """The full path: provision → router resolves → forget → router
    refuses. The cache invalidation is implicit because the router
    checks the registry on every dbname_for() call."""
    from scripts.forget_person import forget
    from scripts.provision_person import provision
    from vm.router import PersonRouter, RoutingError

    provision(ephemeral_person_id)
    r = PersonRouter()
    try:
        assert r.dbname_for("CreditFacility", person_id=ephemeral_person_id)
        forget(ephemeral_person_id)
        with pytest.raises(RoutingError, match="forgotten"):
            r.dbname_for("CreditFacility", person_id=ephemeral_person_id)
    finally:
        r.close()


def test_forget_raises_for_unknown_person() -> None:
    """The registry layer's safeguard surfaces through the script —
    forgetting an unknown person_id is a caller bug, not a silent no-op."""
    from scripts.forget_person import forget
    with pytest.raises(ValueError, match="not registered"):
        forget(uuid.uuid4())
