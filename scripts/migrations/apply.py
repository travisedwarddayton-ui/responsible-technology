"""Idempotent migration runner.

Walks `scripts/migrations/*.sql` in lex order. For each file not yet
recorded in `vm_meta.migrations_applied`, runs it inside its own
transaction and records `(filename, sha256, applied_at)` on success.

Failure semantics:
  - If a migration's SQL raises, the transaction rolls back, the ledger
    row is NOT inserted, and the next call retries the same file. The
    runner exits non-zero so CI/entrypoint pipelines stop.
  - If a previously-applied file's sha256 no longer matches the recorded
    one, the runner raises `MigrationDriftError` and refuses to proceed.
    Migrations are immutable once recorded; the fix is a new numbered
    file, not an edit.

Run via:
  python -m scripts.migrations.apply              # CLI
  apply_pending()                                  # programmatic
"""

from __future__ import annotations

import hashlib
import logging
import pathlib
import sys

from vm.db.postgres import conn

log = logging.getLogger("vm.migrations")

MIGRATIONS_DIR = pathlib.Path(__file__).parent

# The migrations-applied ledger lives in its own schema so it is obviously
# infrastructure (not application data) and is easy to exclude from dumps.
LEDGER_DDL = """
CREATE SCHEMA IF NOT EXISTS vm_meta;
CREATE TABLE IF NOT EXISTS vm_meta.migrations_applied (
  filename    text PRIMARY KEY,
  sha256      text NOT NULL,
  applied_at  timestamptz NOT NULL DEFAULT now()
);
"""


class MigrationDriftError(RuntimeError):
    """Raised when a previously-applied migration file has been edited."""


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_ledger() -> dict[str, str]:
    """Return `{filename: sha256}` for every migration already recorded."""
    with conn() as c, c.cursor() as cur:
        cur.execute(LEDGER_DDL)
        cur.execute("SELECT filename, sha256 FROM vm_meta.migrations_applied")
        return {row["filename"]: row["sha256"] for row in cur.fetchall()}


def _record_applied(filename: str, sha: str) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO vm_meta.migrations_applied (filename, sha256) "
            "VALUES (%s, %s)",
            (filename, sha),
        )


def apply_pending() -> list[str]:
    """Apply any new .sql files in this directory. Returns names applied."""
    ledger = _load_ledger()
    applied: list[str] = []

    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        sql = path.read_text()
        sha = _sha256(sql)

        prior = ledger.get(path.name)
        if prior is not None:
            if prior != sha:
                raise MigrationDriftError(
                    f"migration {path.name} has been edited since it was "
                    f"applied (expected sha256={prior!s}, got {sha!s}). "
                    "Migrations are immutable once recorded; create a new "
                    "numbered file with the change instead."
                )
            log.info("%s: already applied (sha256 match), skipping", path.name)
            continue

        log.info("%s: applying", path.name)
        # Each migration runs in its own transaction. `conn()` commits on
        # clean exit and rolls back on exception. We split the DDL and the
        # ledger insert into two separate connections so that even if the
        # ledger insert fails for some reason, the DDL it just applied is
        # not silently rolled back — but in the common case both succeed
        # and the connection-per-step keeps the trace clean.
        with conn() as c, c.cursor() as cur:
            cur.execute(sql)
        _record_applied(path.name, sha)
        applied.append(path.name)
        log.info("%s: applied", path.name)

    return applied


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    try:
        out = apply_pending()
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
