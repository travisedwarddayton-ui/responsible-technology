"""Atomically provision a per-person Postgres database (ADR-017).

This is the right-to-be-forgotten primitive run in reverse: instead of
`DROP DATABASE`, we `CREATE DATABASE` and then apply the per-person
migration set (`scripts/migrations/*` filtered to `target=person`).

The sequence is:

    1. Insert into `vm_platform.platform.person_registry`
       → row commits BEFORE the CREATE DATABASE so a partial provisioning
         (registry row written, CREATE failed) is detectable + re-runnable.
    2. `CREATE DATABASE vm_person_<uuid>` against the cluster.
       Uses an autocommit connection because CREATE DATABASE cannot run
       inside a transaction.
    3. Apply person-scoped migrations to the new DB via
       `scripts.migrations.apply.apply_pending(dsn=…, target='person')`.

Idempotency:

    - Re-running with the same `person_id` is safe; registry MERGEs on
      existing row, CREATE DATABASE IF NOT EXISTS would be ideal but
      Postgres doesn't support it — so we check existence via
      pg_database first.
    - If a step fails partway, the next invocation picks up where the
      last one left off.

Rollback on failure:

    - If CREATE DATABASE fails, we DO NOT delete the registry row — the
      operator can retry. Re-running is the recovery path.
    - If migrations fail mid-fan-out, the database exists but is
      partially migrated. The migration runner is itself idempotent and
      records per-file sha — re-running picks up from where it broke.

Requires Postgres SUPERUSER (or CREATEDB) for the CREATE DATABASE step.
Inside the container the `vm` role has SUPERUSER; in production this
should be a separate "provisioner" role with CREATEDB but NOT login
access from the app code paths.

Usage:
    python -m scripts.provision_person <person_id_uuid>
    python -m scripts.provision_person --auto   # generate a new uuid
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from uuid import UUID, uuid4

import psycopg
from urllib.parse import urlparse, urlunparse

from scripts.migrations.apply import apply_pending
from vm.db.registry import (
    dbname_for,
    is_valid_dbname,
    register_person,
)

log = logging.getLogger("vm.provision_person")

# CREATE DATABASE requires SUPERUSER (or CREATEDB). The provisioner DSN
# is separate from the runtime DSN so the app role doesn't need CREATEDB.
PROVISIONER_DSN = os.getenv(
    # Dedicated admin-DB env var: connecting to the `postgres` admin DB
    # is required for CREATE DATABASE which cannot run inside the target
    # vm DB. Falls back to docker-network hostname (`postgres`) which is
    # the path the service container actually uses; CLI invocations
    # outside the container should set VM_PROVISIONER_ADMIN_DATABASE_URL
    # to a host-reachable DSN.
    "VM_PROVISIONER_ADMIN_DATABASE_URL",
    "postgresql://vm:vm@postgres:5432/postgres",
)


def _provisioner_dsn_for(dbname: str) -> str:
    """A DSN that points at `dbname` with PROVISIONER credentials.

    Migrations against a freshly-created per-person DB must run as the
    privileged role — vm_app has only CONNECT, not CREATE on schema.
    The application path uses vm_app via the PersonRouter; provisioning
    deliberately uses the elevated role and is the only place that does.
    """
    parts = urlparse(PROVISIONER_DSN)
    return urlunparse(parts._replace(path="/" + dbname))


def _db_exists(dbname: str) -> bool:
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
        return cur.fetchone() is not None


def _create_database(dbname: str) -> None:
    """Run `CREATE DATABASE <dbname>` against the cluster. Uses an
    autocommit connection because CREATE DATABASE can't run in a tx."""
    if not is_valid_dbname(dbname):
        raise ValueError(
            f"refusing to CREATE DATABASE on dbname {dbname!r}: does not "
            "match the vm_person_<32_hex> shape (defence-in-depth)."
        )
    if _db_exists(dbname):
        log.info("%s: already exists, skipping CREATE", dbname)
        return
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        # Bare identifier interpolation is required (parameter binding
        # doesn't apply to identifiers). The dbname_re check above is
        # the safety net.
        cur.execute(f"CREATE DATABASE {dbname}")
    log.info("%s: created", dbname)


def _grant_app_role(dbname: str) -> None:
    """Grant the runtime role (vm_app) connect access to the new DB.
    Schema-/table-level grants come from schema.sql and the incremental
    migrations themselves."""
    with psycopg.connect(PROVISIONER_DSN, autocommit=True) as c, c.cursor() as cur:
        cur.execute(f"GRANT CONNECT ON DATABASE {dbname} TO vm_app")


def _apply_baseline_schema(dbname: str) -> None:
    """Apply `src/vm/db/schema.sql` to the freshly-created per-person
    database. This is the pre-ADR-017 baseline — it creates the
    identity / wallet / credit / activity / rg / audit / vault
    schemas + tables every Person needs.

    Idempotent — schema.sql is all-`IF NOT EXISTS`, so a re-run on an
    already-applied DB is a no-op. Per ADR-017 follow-up, schema.sql
    will be split into person.sql + platform.sql; for commit 8 we land
    the full baseline into each per-person DB and let the unused
    platform-tables sit empty."""
    import pathlib
    schema_path = pathlib.Path(__file__).resolve().parent.parent / "src" / "vm" / "db" / "schema.sql"
    if not schema_path.exists():
        # Container path (everything lives under /app)
        schema_path = pathlib.Path("/app/src/vm/db/schema.sql")
    sql = schema_path.read_text()
    target_dsn = _provisioner_dsn_for(dbname)
    with psycopg.connect(target_dsn, autocommit=True) as c, c.cursor() as cur:
        cur.execute(sql)
    log.info("%s: baseline schema applied", dbname)


def _seed_compliance_catalog(dbname: str) -> None:
    """Mirror the lawful_basis catalogue (`compliance.processing_basis`)
    into the fresh per-person DB.

    Every per-person DB needs the same purpose-to-basis map so
    `with_purpose(cur, 'consumer_credit_decision')` accepts the
    purpose inside it. The source-of-truth catalogue lives at
    `ontology/compliance/processing_basis.yaml` (ADR-013) and is
    upserted by `vm.compliance.load_catalog_from_yaml`, which uses
    the active scoped DSN — so we wrap it in scoped_dsn() to point
    at the per-person DB without polluting the process DSN.
    """
    import pathlib
    from vm.compliance import load_catalog_from_yaml
    from vm.db import scoped_dsn
    yaml_path = pathlib.Path("/app/ontology/compliance/processing_basis.yaml")
    if not yaml_path.exists():
        yaml_path = (pathlib.Path(__file__).resolve().parent.parent
                     / "ontology" / "compliance" / "processing_basis.yaml")
    target_dsn = _provisioner_dsn_for(dbname)
    with scoped_dsn(target_dsn):
        n = load_catalog_from_yaml(yaml_path)
    log.info("%s: lawful-basis catalog: %d entries", dbname, n)


def provision(person_id: UUID | str) -> dict:
    """Provision the per-person DB for `person_id`. Returns a summary
    `{person_id, dbname, created, migrations_applied}`. Idempotent.
    """
    if isinstance(person_id, str):
        person_id = UUID(person_id)
    target_dbname = dbname_for(person_id)

    # 1 ── Registry row (commits before CREATE; resumable on failure)
    registered_dbname = register_person(person_id)
    if registered_dbname != target_dbname:
        # Shouldn't happen — registry computes dbname_for() itself — but
        # if a manual row ever drifts we surface it loudly.
        raise RuntimeError(
            f"registry returned dbname {registered_dbname!r} for "
            f"person_id {person_id}; expected {target_dbname!r}"
        )

    # 2 ── CREATE DATABASE + baseline schema + connect-grant + catalogs
    pre_existed = _db_exists(target_dbname)
    _create_database(target_dbname)
    _grant_app_role(target_dbname)
    _apply_baseline_schema(target_dbname)
    _seed_compliance_catalog(target_dbname)

    # 3 ── Apply person-scoped migrations as the PROVISIONER role —
    # the freshly-created DB is owned by vm and vm_app has only CONNECT;
    # the migration SQL itself contains the table-level GRANTs back to
    # vm_app so the runtime path works once the migrations land.
    person_dsn = _provisioner_dsn_for(target_dbname)
    applied = apply_pending(dsn=person_dsn, target="person")

    return {
        "person_id":          str(person_id),
        "dbname":             target_dbname,
        "created":            not pre_existed,
        "migrations_applied": applied,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="vm.provision_person")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument(
        "person_id",
        nargs="?",
        help="UUID of the Person to provision",
    )
    g.add_argument(
        "--auto",
        action="store_true",
        help="Generate a fresh UUID and provision against it (development)",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    args = _parse_args(argv)
    pid = uuid4() if args.auto else UUID(args.person_id)
    summary = provision(pid)
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
