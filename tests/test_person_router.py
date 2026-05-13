"""ADR-017 — PersonRouter resolution contract.

Tests the in-process resolver that the application layer will use
to issue connections. Each test isolates its own person_id and
cleans the registry on teardown.

What we are protecting:
    - Platform-scoped concepts route to `vm_platform`, regardless
      of person_id (passing one is a no-op).
    - Person-scoped concepts route to `vm_person_<uuid>` for the
      registered+active person.
    - Person-scoped concepts WITHOUT a person_id fail closed.
    - Forgotten persons fail closed at the router (no leak via
      stale dbname).
    - Unknown concepts fail closed.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from typing import Iterator

import psycopg
import pytest
from psycopg.rows import dict_row

SU_PLATFORM_DSN = os.getenv(
    "VM_TEST_SUPERUSER_PLATFORM_DSN",
    "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
)


@contextmanager
def _platform_su_cursor() -> Iterator[psycopg.Cursor]:
    with psycopg.connect(SU_PLATFORM_DSN, row_factory=dict_row,
                         autocommit=False) as c, c.cursor() as cur:
        try:
            yield cur
            c.commit()
        except Exception:
            c.rollback()
            raise


@pytest.fixture
def registered_person() -> Iterator[uuid.UUID]:
    """A person_id that exists in platform.person_registry with status=active
    for the duration of the test. Cleaned up by deleting the row."""
    from vm.db.registry import register_person
    pid = uuid.uuid4()
    register_person(pid)
    try:
        yield pid
    finally:
        with _platform_su_cursor() as cur:
            cur.execute(
                "DELETE FROM platform.person_registry WHERE person_id = %s",
                (str(pid),),
            )


@pytest.fixture
def router():
    """A fresh PersonRouter per test — the in-process concept cache and
    connection pool are bounded so a new instance keeps tests independent."""
    from vm.router import PersonRouter
    r = PersonRouter()
    try:
        yield r
    finally:
        r.close()


# ── Concept lookup ──────────────────────────────────────────────────────


def test_lookup_platform_concept_returns_platform_db(router) -> None:
    """The 4 platform-scoped concepts route to vm_platform."""
    for name in ("Rule", "Feature", "Operator", "Jurisdiction"):
        dbname = router.dbname_for(name)
        assert dbname == "vm_platform", (
            f"{name} should be platform-scoped → vm_platform, got {dbname!r}"
        )


def test_lookup_person_concept_requires_person_id(router) -> None:
    """Person-scoped concepts without person_id fail closed."""
    from vm.router import RoutingError
    for name in ("Person", "CreditFacility", "LimitEvent",
                 "Drawdown", "Binding", "RiskSignal", "ComplianceCase"):
        with pytest.raises(RoutingError, match="person_id is required"):
            router.dbname_for(name)


def test_lookup_person_concept_routes_to_vm_person_dbname(
    router, registered_person
) -> None:
    """Person-scoped concept + active person_id → vm_person_<hex>."""
    expected = f"vm_person_{registered_person.hex}"
    for name in ("Person", "CreditFacility", "LimitEvent",
                 "Drawdown", "Binding", "RiskSignal", "ComplianceCase"):
        assert router.dbname_for(name, person_id=registered_person) == expected


def test_lookup_unknown_concept_fails_closed(router) -> None:
    from vm.router import RoutingError
    with pytest.raises(RoutingError, match="not found in FalkorDB"):
        router.dbname_for("ThisConceptDoesNotExist", person_id=uuid.uuid4())


def test_lookup_person_concept_with_unregistered_person_fails(router) -> None:
    """Person-scoped concept + unknown person_id → RoutingError. The
    router never returns a 'default' connection — that would be a
    cross-person leak waiting to happen."""
    from vm.router import RoutingError
    with pytest.raises(RoutingError, match="not registered or has been forgotten"):
        router.dbname_for("CreditFacility", person_id=uuid.uuid4())


def test_lookup_person_concept_with_forgotten_person_fails(
    router, registered_person
) -> None:
    """Forgotten person → router refuses, BEFORE the DROP DATABASE
    (which is the next stage)."""
    from vm.db.registry import mark_deleted
    from vm.router import RoutingError
    mark_deleted(registered_person)
    with pytest.raises(RoutingError, match="not registered or has been forgotten"):
        router.dbname_for("CreditFacility", person_id=registered_person)


# ── In-process caching ─────────────────────────────────────────────────


def test_concept_cache_is_used_after_first_lookup(router) -> None:
    """Second call must use the in-process cache — invalidating it
    forces a re-fetch path that is otherwise unobservable."""
    router.dbname_for("Rule")
    cached = dict(router._concept_cache)
    assert "Rule" in cached
    router.invalidate_concept_cache("Rule")
    assert "Rule" not in router._concept_cache
    router.dbname_for("Rule")
    assert "Rule" in router._concept_cache


def test_invalidate_concept_cache_with_none_clears_everything(router) -> None:
    router.dbname_for("Rule")
    router.dbname_for("Feature")
    assert len(router._concept_cache) >= 2
    router.invalidate_concept_cache()
    assert router._concept_cache == {}


# ── Connection context manager ─────────────────────────────────────────


def test_connection_yields_psycopg_connection_to_platform_db(router) -> None:
    """For platform-scoped concepts the yielded connection runs against
    vm_platform — proved by reading current_database()."""
    with router.connection("Rule") as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database() AS db")
        row = cur.fetchone()
        assert row["db"] == "vm_platform"


def test_connection_pool_evicts_lru(router, registered_person) -> None:
    """Acquiring beyond the pool cap evicts the oldest dbname's
    connection. We can verify by setting the cap small + watching the
    pool order."""
    # Shrink the pool to make eviction observable in 2 hits.
    router._max_open_dbnames = 1

    # First hit opens connection #1 (platform db).
    with router.connection("Rule"):
        pass
    assert "vm_platform" in router._conns
    assert len(router._conns) == 1

    # Second hit on a different dbname → evict vm_platform.
    # NOTE: we can't actually open the vm_person_<uuid> connection
    # because the DB itself doesn't exist yet (provisioning is a
    # separate test). So this assertion is structural — once we add
    # provisioning fixtures we'll exercise the full path.
    # For now, just confirm the eviction logic works on the platform DB.
    router._max_open_dbnames = 0
    router._evict_if_needed()
    assert router._conns == {}
