-- 004_person_registry.sql
-- ADR-017 — per-person database partitioning runtime support.
--
-- The shared `vm_platform` database holds one row per Person, mapping
-- `person_id -> dbname` (`vm_person_<uuid_no_hyphens>`). The PersonRouter
-- (src/vm/router/person_router.py) reads this registry at request entry
-- to resolve which database a person-scoped query targets.
--
-- `status` flips to 'deleted' BEFORE the DROP DATABASE in
-- scripts/forget_person.py — so a partial right-to-delete (registry
-- flipped, DROP failed) is recoverable by re-running forget_person,
-- and the router refuses to issue connections to 'deleted' rows.
--
-- This migration is applied AGAINST `vm_platform` only (the shared
-- catalogue DB). It should NOT be applied to per-person databases;
-- per-person migrations are 001/002/003/etc. as before, applied to
-- each `vm_person_<uuid>` by the per-person migration runner.

-- The `platform` schema collects the shared-catalogue tables that have
-- no person association. Operator + Rule + Feature catalogues will
-- eventually live alongside; person_registry is the first table.
CREATE SCHEMA IF NOT EXISTS platform;

CREATE TABLE IF NOT EXISTS platform.person_registry (
  person_id      uuid         PRIMARY KEY,
  dbname         text         NOT NULL UNIQUE,
  status         text         NOT NULL DEFAULT 'active'
                              CHECK (status IN ('active', 'deleted')),
  provisioned_at timestamptz  NOT NULL DEFAULT now(),
  deleted_at     timestamptz,

  -- Sanity check: the dbname must look like vm_person_<32_hex>, which
  -- is uuid-without-hyphens. Postgres identifiers cannot contain
  -- hyphens unquoted, so we strip them at provision time.
  CONSTRAINT person_registry_dbname_format
    CHECK (dbname ~ '^vm_person_[0-9a-f]{32}$'),

  -- A deleted row MUST have a deleted_at; an active row MUST NOT.
  CONSTRAINT person_registry_deleted_consistency
    CHECK (
      (status = 'active'  AND deleted_at IS NULL) OR
      (status = 'deleted' AND deleted_at IS NOT NULL)
    )
);

COMMENT ON TABLE platform.person_registry IS
  'ADR-017 — maps person_id to the per-person Postgres database. '
  'Single source of truth for the PersonRouter. Right-to-delete flips '
  'status=deleted; the actual DROP DATABASE follows.';

COMMENT ON COLUMN platform.person_registry.dbname IS
  'Per-person database name in form vm_person_<uuid_hex_no_hyphens>. '
  '32-hex constraint is enforced both here and in scripts/provision_person.py.';

CREATE INDEX IF NOT EXISTS idx_person_registry_status
  ON platform.person_registry (status, provisioned_at DESC);

-- Per ADR-017's purpose-binding-via-topology claim: vm_app holds the
-- credentials inside the running service but it MUST NOT have CREATE
-- DATABASE — that privilege belongs to the provisioner role only. We
-- grant SELECT/INSERT/UPDATE on the registry so the router can do its
-- lookup work and forget_person can flip status. The DROP DATABASE
-- runs via a privileged role outside this connection.
GRANT USAGE ON SCHEMA platform TO vm_app;
GRANT SELECT, INSERT, UPDATE ON platform.person_registry TO vm_app;
