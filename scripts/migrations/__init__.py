"""Incremental SQL migrations on top of `src/vm/db/schema.sql`.

The baseline schema in `schema.sql` is applied by `scripts.bootstrap` on
every container start (idempotent — `CREATE TABLE IF NOT EXISTS` etc.).
Anything that **extends** that schema after the baseline was first cut
lives here as a numbered `NNN_description.sql` file, applied by
`scripts.migrations.apply.apply_pending()`.

Contract:
  - Filenames are `NNN_lower_snake_case.sql`, three-digit zero-padded.
  - Each file is applied exactly once per database, recorded by
    `(filename, sha256, applied_at)` in `vm_meta.migrations_applied`.
  - Migration files are **immutable** once recorded — editing one after
    it has been applied is a hard error; create a new numbered file
    instead. (The runner enforces this via sha256 check.)
  - SQL inside should be additive and idempotent at the statement level
    where reasonable (`CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT
    EXISTS`) so a half-applied migration that fails mid-way can be
    safely re-run.
"""
