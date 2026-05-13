"""ADR-017 — platform.person_registry CRUD contract tests.

Exercises the real vm_platform database inside the running container.
Each test inserts + deletes its own person_id, so re-runs don't poison
the registry; the test container retains nothing across runs.

The registry is the load-bearing artefact for the routing layer — every
property tested here protects something the router relies on:

    - person_id is unique (PK)                    → router collisions impossible
    - dbname is unique (UNIQUE)                   → no two persons share a DB
    - dbname shape is constrained (CHECK)         → CREATE/DROP DATABASE is safe
    - active⇄deleted state transitions (CHECK)    → right-to-delete is auditable
    - register-after-forget refuses               → forgotten ids cannot be reused
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from typing import Iterator

import psycopg
import pytest
from psycopg.rows import dict_row

# vm_platform DSN — fixtures + tests share it. The bootstrap step in
# wait_and_bootstrap.py is responsible for creating vm_platform +
# applying migration 004 before the test process runs.
PLATFORM_DSN = os.getenv(
    "VM_PLATFORM_DATABASE_URL",
    "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
)
# Some tests need superuser to bypass GRANTs (cleanup, table inspection).
SU_PLATFORM_DSN = os.getenv(
    "VM_TEST_SUPERUSER_PLATFORM_DSN",
    "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
)


@contextmanager
def _platform_su_cursor() -> Iterator[psycopg.Cursor]:
    """Superuser cursor against vm_platform — used by teardown to scrub
    test rows that the vm_app role lacks DELETE on."""
    with psycopg.connect(SU_PLATFORM_DSN, row_factory=dict_row,
                         autocommit=False) as c, c.cursor() as cur:
        try:
            yield cur
            c.commit()
        except Exception:
            c.rollback()
            raise


@pytest.fixture
def fresh_person_id() -> Iterator[uuid.UUID]:
    """A unique person_id that gets purged from the registry on teardown
    so re-runs against the same container don't trip the UNIQUE constraint."""
    pid = uuid.uuid4()
    try:
        yield pid
    finally:
        with _platform_su_cursor() as cur:
            cur.execute(
                "DELETE FROM platform.person_registry WHERE person_id = %s",
                (str(pid),),
            )


# ── Schema contract ─────────────────────────────────────────────────────


def test_person_registry_table_exists() -> None:
    """Migration 004 ran; the table and its constraints are in place."""
    with psycopg.connect(PLATFORM_DSN, row_factory=dict_row) as c, c.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'platform' AND table_name = 'person_registry'"
        )
        assert cur.fetchone(), "platform.person_registry missing — migration 004 not applied"


def test_dbname_format_constraint_rejects_garbage(fresh_person_id) -> None:
    """The CHECK constraint refuses dbnames that don't match
    `vm_person_<32_hex>` — defence-in-depth against a future bug
    string-interpolating an attacker value into CREATE/DROP DATABASE."""
    with psycopg.connect(SU_PLATFORM_DSN) as c, c.cursor() as cur:
        with pytest.raises(psycopg.errors.CheckViolation):
            cur.execute(
                "INSERT INTO platform.person_registry (person_id, dbname) "
                "VALUES (%s, %s)",
                (str(fresh_person_id), "vm_person_NOT_HEX"),
            )


def test_active_row_cannot_have_deleted_at(fresh_person_id) -> None:
    """state-consistency CHECK: active row + deleted_at set → rejected."""
    with psycopg.connect(SU_PLATFORM_DSN) as c, c.cursor() as cur:
        with pytest.raises(psycopg.errors.CheckViolation):
            cur.execute(
                "INSERT INTO platform.person_registry "
                "(person_id, dbname, status, deleted_at) "
                "VALUES (%s, %s, 'active', now())",
                (str(fresh_person_id), f"vm_person_{fresh_person_id.hex}"),
            )


# ── Python CRUD ─────────────────────────────────────────────────────────


def test_register_person_writes_deterministic_dbname(fresh_person_id) -> None:
    from vm.db.registry import dbname_for, register_person
    dbname = register_person(fresh_person_id)
    assert dbname == dbname_for(fresh_person_id)
    assert dbname == f"vm_person_{fresh_person_id.hex}"


def test_register_person_is_idempotent_for_active(fresh_person_id) -> None:
    """Calling register_person twice with the same active id returns the
    same dbname both times — no UNIQUE violation, no duplicate row."""
    from vm.db.registry import register_person
    first  = register_person(fresh_person_id)
    second = register_person(fresh_person_id)
    assert first == second

    with psycopg.connect(PLATFORM_DSN, row_factory=dict_row) as c, c.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM platform.person_registry "
            "WHERE person_id = %s",
            (str(fresh_person_id),),
        )
        assert cur.fetchone()["n"] == 1


def test_get_person_dbname_returns_for_active(fresh_person_id) -> None:
    from vm.db.registry import get_person_dbname, register_person
    register_person(fresh_person_id)
    assert get_person_dbname(fresh_person_id) == f"vm_person_{fresh_person_id.hex}"


def test_get_person_dbname_returns_none_for_unknown() -> None:
    from vm.db.registry import get_person_dbname
    assert get_person_dbname(uuid.uuid4()) is None


def test_mark_deleted_flips_and_then_hides_from_get(fresh_person_id) -> None:
    """After mark_deleted the registry row exists but
    get_person_dbname returns None — the router refuses connections."""
    from vm.db.registry import (
        get_person_dbname, mark_deleted, register_person,
    )
    register_person(fresh_person_id)
    assert get_person_dbname(fresh_person_id) is not None

    transitioned = mark_deleted(fresh_person_id)
    assert transitioned is True
    assert get_person_dbname(fresh_person_id) is None


def test_mark_deleted_is_idempotent(fresh_person_id) -> None:
    """Second mark_deleted on the same id returns False (no state change)."""
    from vm.db.registry import mark_deleted, register_person
    register_person(fresh_person_id)
    assert mark_deleted(fresh_person_id) is True
    assert mark_deleted(fresh_person_id) is False


def test_mark_deleted_raises_for_unknown_person() -> None:
    from vm.db.registry import mark_deleted
    with pytest.raises(ValueError, match="not registered"):
        mark_deleted(uuid.uuid4())


def test_register_after_forget_refuses(fresh_person_id) -> None:
    """A forgotten person_id cannot be re-provisioned — the
    right-to-delete contract is terminal. Issuing a new person_id is
    the correct path."""
    from vm.db.registry import mark_deleted, register_person
    register_person(fresh_person_id)
    mark_deleted(fresh_person_id)
    with pytest.raises(ValueError, match="previously forgotten"):
        register_person(fresh_person_id)


def test_is_valid_dbname_accepts_canonical_shape() -> None:
    from vm.db.registry import dbname_for, is_valid_dbname
    pid = uuid.uuid4()
    assert is_valid_dbname(dbname_for(pid))


@pytest.mark.parametrize("bad", [
    "vm_person_",                                   # no uuid
    "vm_person_xyz",                                # not hex
    "vm_person_" + "a" * 31,                        # 31 chars
    "vm_person_" + "a" * 33,                        # 33 chars
    "VM_person_" + "a" * 32,                        # wrong case
    "drop database vm; --",                         # injection bait
    "vm_app",                                       # unrelated DB
])
def test_is_valid_dbname_rejects_drift(bad) -> None:
    from vm.db.registry import is_valid_dbname
    assert not is_valid_dbname(bad)
