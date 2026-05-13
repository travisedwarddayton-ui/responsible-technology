"""Postgres connection helpers + schema applicator.

Single source for getting a connection. Reads VM_DATABASE_URL from env
as the process-wide default; `scoped_dsn` overrides it for the duration
of a context — used by the i2c webhook handler (ADR-017) to point all
the legacy `cursor()` callsites at the per-person DB for one request.
"""

from __future__ import annotations

import contextvars
import os
import pathlib
import psycopg
from psycopg.rows import dict_row
from contextlib import contextmanager
from typing import Iterator

DATABASE_URL = os.getenv(
    "VM_DATABASE_URL",
    "postgresql://vm:vm@localhost:5432/vm",
)

SCHEMA_SQL = pathlib.Path(__file__).parent / "schema.sql"

# Per-request override of the connection target. ContextVar (not
# thread-local) so it works under asyncio without leaking across tasks.
# Default `None` means "use VM_DATABASE_URL".
_scoped_dsn: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vm_db_scoped_dsn", default=None,
)


@contextmanager
def scoped_dsn(dsn: str) -> Iterator[None]:
    """Override the connection target for callsites inside this block.

    Used by the i2c webhook router so Evaluator.commit() + append_event()
    write into `vm_person_<uuid>` without those modules needing to know
    about routing. Nests cleanly: an inner scoped_dsn() restores the
    outer value on exit.
    """
    token = _scoped_dsn.set(dsn)
    try:
        yield
    finally:
        _scoped_dsn.reset(token)


def _active_dsn() -> str:
    """The DSN every conn() will use right now."""
    return _scoped_dsn.get() or DATABASE_URL


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    """Yield a connection in a transaction. Commits on clean exit."""
    with psycopg.connect(_active_dsn(), row_factory=dict_row, autocommit=False) as c:
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


@contextmanager
def cursor() -> Iterator[psycopg.Cursor]:
    """Yield a (connection-managed) cursor. Convenience for one-shot queries."""
    with conn() as c, c.cursor() as cur:
        yield cur


def apply_schema() -> int:
    """Apply schema.sql idempotently. Returns the schema_version after apply."""
    sql = SCHEMA_SQL.read_text()
    with cursor() as cur:
        cur.execute(sql)
        cur.execute("SELECT max(version) AS v FROM vm_meta.schema_version")
        row = cur.fetchone()
        return int(row["v"] or 0)


def schema_version() -> int:
    with cursor() as cur:
        cur.execute("SELECT max(version) AS v FROM vm_meta.schema_version")
        row = cur.fetchone()
        return int(row["v"] or 0)


if __name__ == "__main__":
    v = apply_schema()
    print(f"schema applied · version={v}")
