"""Idempotent migration runner.

Walks `scripts/migrations/*.sql` in lex order. For each file not yet
recorded in `vm_meta.migrations_applied` (in the target DB), runs it
inside its own transaction and records `(filename, sha256, applied_at)`
on success.

Per ADR-017 — migrations are classified `person` or `platform` via
`manifest.yaml`. The runner can be pointed at any DSN; the
`--target {all,person,platform}` flag filters which files apply, so a
single runner serves three jobs:

  · `--target all`       legacy/single-DB mode (default, backward-compat)
  · `--target platform`  vm_platform — runs only platform-scoped migrations
  · `--target person`    one vm_person_<uuid> — runs person-scoped migrations

Failure semantics:
  - If a migration's SQL raises, the transaction rolls back, the ledger
    row is NOT inserted, and the next call retries the same file. The
    runner exits non-zero so CI/entrypoint pipelines stop.
  - If a previously-applied file's sha256 no longer matches the recorded
    one, the runner raises `MigrationDriftError` and refuses to proceed.
    Migrations are immutable once recorded; the fix is a new numbered
    file, not an edit.

Run via:
  python -m scripts.migrations.apply                       # all → VM_DATABASE_URL
  python -m scripts.migrations.apply --target platform     # only platform → VM_DATABASE_URL
  python -m scripts.migrations.apply --dsn $DSN --target person
  apply_pending(dsn=..., target='person')                  # programmatic
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import pathlib
import sys
from contextlib import contextmanager
from typing import Iterator

import psycopg
import yaml
from psycopg.rows import dict_row

log = logging.getLogger("vm.migrations")

MIGRATIONS_DIR = pathlib.Path(__file__).parent
MANIFEST_PATH = MIGRATIONS_DIR / "manifest.yaml"

# The migrations-applied ledger lives in its own schema so it is obviously
# infrastructure (not application data) and is easy to exclude from dumps.
# It is created once per target database; each per-person DB has its own
# ledger so partial fan-outs are resumable (ADR-017).
LEDGER_DDL = """
CREATE SCHEMA IF NOT EXISTS vm_meta;
CREATE TABLE IF NOT EXISTS vm_meta.migrations_applied (
  filename    text PRIMARY KEY,
  sha256      text NOT NULL,
  applied_at  timestamptz NOT NULL DEFAULT now()
);
"""

VALID_TARGETS = {"all", "person", "platform"}
DEFAULT_TARGET_FOR_UNCLASSIFIED = "person"


class MigrationDriftError(RuntimeError):
    """Raised when a previously-applied migration file has been edited."""


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_manifest() -> dict[str, str]:
    """Read `manifest.yaml` → `{filename: target}`. Returns empty dict if
    the manifest file is missing (legacy single-DB layout)."""
    if not MANIFEST_PATH.exists():
        return {}
    raw = yaml.safe_load(MANIFEST_PATH.read_text()) or {}
    # Validate that every declared target is a known one — fail-closed.
    for fname, target in raw.items():
        if target not in {"person", "platform"}:
            raise ValueError(
                f"{MANIFEST_PATH}: file {fname!r} has invalid target "
                f"{target!r}; must be 'person' or 'platform'"
            )
    return raw


def _classify(filename: str, manifest: dict[str, str]) -> str:
    """Return the target ('person' or 'platform') for a migration file."""
    return manifest.get(filename, DEFAULT_TARGET_FOR_UNCLASSIFIED)


@contextmanager
def _conn(dsn: str) -> Iterator[psycopg.Connection]:
    """Yield a psycopg connection on the given DSN. Commits on clean exit."""
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=False) as c:
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


def _load_ledger(dsn: str) -> dict[str, str]:
    """Return `{filename: sha256}` for every migration already recorded in
    the target database. Ensures the ledger schema/table exist first."""
    with _conn(dsn) as c, c.cursor() as cur:
        cur.execute(LEDGER_DDL)
        cur.execute("SELECT filename, sha256 FROM vm_meta.migrations_applied")
        return {row["filename"]: row["sha256"] for row in cur.fetchall()}


def _record_applied(dsn: str, filename: str, sha: str) -> None:
    with _conn(dsn) as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO vm_meta.migrations_applied (filename, sha256) "
            "VALUES (%s, %s)",
            (filename, sha),
        )


def _default_dsn() -> str:
    """Match the convention used by vm.db.postgres — VM_DATABASE_URL or the
    in-container default. Kept here so apply.py is usable as a thin script
    without dragging the full vm package onto sys.path."""
    return os.getenv(
        "VM_DATABASE_URL",
        "postgresql://vm:vm@localhost:5432/vm",
    )


def apply_pending(*, dsn: str | None = None, target: str = "all") -> list[str]:
    """Apply pending migrations to `dsn`, filtered by `target`.

    target='all' applies every file (legacy single-DB mode).
    target='person' / 'platform' applies only files whose manifest entry
    matches; unclassified files default to 'person'.
    """
    if target not in VALID_TARGETS:
        raise ValueError(
            f"target {target!r} not in {sorted(VALID_TARGETS)}"
        )
    dsn = dsn or _default_dsn()
    manifest = _load_manifest()
    ledger = _load_ledger(dsn)
    applied: list[str] = []

    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        klass = _classify(path.name, manifest)
        if target != "all" and klass != target:
            log.debug("%s: target=%s, skip (file is %s)", path.name, target, klass)
            continue

        sql = path.read_text()
        sha = _sha256(sql)

        prior = ledger.get(path.name)
        if prior is not None:
            if prior != sha:
                raise MigrationDriftError(
                    f"migration {path.name} has been edited since it was "
                    f"applied to {dsn} (expected sha256={prior!s}, got "
                    f"{sha!s}). Migrations are immutable once recorded; "
                    "create a new numbered file with the change instead."
                )
            log.info("%s: already applied (sha256 match), skipping", path.name)
            continue

        log.info("%s: applying to %s [%s]", path.name, dsn, klass)
        # Each migration runs in its own transaction. `_conn()` commits on
        # clean exit and rolls back on exception. We split the DDL and the
        # ledger insert into two separate connections so that even if the
        # ledger insert fails for some reason, the DDL it just applied is
        # not silently rolled back — but in the common case both succeed
        # and the connection-per-step keeps the trace clean.
        with _conn(dsn) as c, c.cursor() as cur:
            cur.execute(sql)
        _record_applied(dsn, path.name, sha)
        applied.append(path.name)
        log.info("%s: applied", path.name)

    return applied


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="vm.migrations.apply")
    p.add_argument(
        "--dsn",
        default=None,
        help="Postgres DSN (defaults to $VM_DATABASE_URL)",
    )
    p.add_argument(
        "--target",
        choices=sorted(VALID_TARGETS),
        default="all",
        help="Filter migrations by manifest classification "
             "(default: all — legacy single-DB mode)",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    args = _parse_args(argv)
    try:
        out = apply_pending(dsn=args.dsn, target=args.target)
    except MigrationDriftError as e:
        print(f"FATAL: {e}", file=sys.stderr)
        return 2
    if out:
        print(f"applied: {out}")
    else:
        print("no migrations to apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
