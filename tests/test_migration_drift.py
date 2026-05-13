"""Migration immutability test — once a migration has been applied,
editing the file MUST be detected as drift, not silently re-run or
silently ignored. The runner is the gate; CI is the alarm.

Tests the actual `python -m scripts.migrations.apply` CLI behaviour
under a poisoned ledger, because the migration runner is designed to
run as `vm` (SUPERUSER) inside the rt-init program and a unit-test
that imports it as a library would have to fake the connection.
Subprocess-based testing exercises the real entry point with the real
env.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from typing import Any, Iterator

import pytest

from tests.conftest import _su_cursor

MIGRATIONS_DIR = "/app/scripts/migrations"
TARGET_MIGRATION = "001_decisions_replay.sql"


def _real_sha256(filename: str) -> str:
    path = os.path.join(MIGRATIONS_DIR, filename)
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _run_apply(env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Invoke the migration CLI in a subprocess with a deterministic env."""
    env = {
        "PATH": "/opt/venv/bin:/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH": "/app/src:/app",
        "VM_DATABASE_URL": "postgresql://vm:vm@127.0.0.1:5432/vm",  # SUPERUSER
    }
    if env_overrides:
        env.update(env_overrides)
    # Post-ADR-017: the legacy `vm` DB is person-scoped. Platform-scoped
    # migrations land in vm_platform via a separate invocation. Asking
    # this CLI for `--target person` is the production-correct shape
    # for the single-DB legacy path that test_migration_drift was
    # written against.
    return subprocess.run(
        ["/opt/venv/bin/python", "-m", "scripts.migrations.apply",
         "--target", "person"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


@pytest.fixture
def poisoned_ledger() -> Iterator[dict[str, Any]]:
    """Override sha256 for the target migration to an obviously-fake
    value, restore on teardown."""
    real = _real_sha256(TARGET_MIGRATION)
    fake = "0" * 64

    with _su_cursor() as cur:
        cur.execute(
            "UPDATE vm_meta.migrations_applied SET sha256 = %s WHERE filename = %s",
            (fake, TARGET_MIGRATION),
        )

    try:
        yield {"filename": TARGET_MIGRATION, "real": real, "fake": fake}
    finally:
        with _su_cursor() as cur:
            cur.execute(
                "UPDATE vm_meta.migrations_applied SET sha256 = %s WHERE filename = %s",
                (real, TARGET_MIGRATION),
            )


def test_drift_exits_nonzero_and_names_the_file(poisoned_ledger: dict) -> None:
    """Poisoned ledger → migration runner refuses + exits 2."""
    result = _run_apply()
    assert result.returncode == 2, (
        f"expected exit 2 on drift, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert poisoned_ledger["filename"] in result.stderr, (
        f"error message must name the drifted file:\n{result.stderr}"
    )
    assert "immutable" in result.stderr.lower(), (
        f"error message must explain the immutability contract:\n{result.stderr}"
    )


def test_clean_ledger_is_idempotent_via_cli() -> None:
    """Clean ledger → runner runs to completion + reports no work + exits 0."""
    result = _run_apply()
    assert result.returncode == 0, (
        f"clean run should exit 0, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "no migrations to apply" in result.stdout.lower(), result.stdout
