"""Single-container bootstrap launcher.

Polls postgres + falkordb + the embed endpoint, then defers to
`scripts.bootstrap` (idempotent). Exits 0 on success so supervisord
marks rt-init as EXITED rather than retrying.
"""

from __future__ import annotations

import os
import socket
import sys
import time
import urllib.request


def wait_tcp(host: str, port: int, label: str, timeout_s: float = 180.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2.0):
                print(f"[wait] {label} {host}:{port} ready", flush=True)
                return
        except OSError:
            time.sleep(2.0)
    raise SystemExit(f"[wait] {label} {host}:{port} never came up within {timeout_s}s")


def wait_http(url: str, label: str, timeout_s: float = 300.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3.0) as resp:
                if 200 <= resp.status < 500:
                    print(f"[wait] {label} {url} returned {resp.status}", flush=True)
                    return
        except Exception:
            time.sleep(3.0)
    raise SystemExit(f"[wait] {label} {url} never responded within {timeout_s}s")


def main() -> int:
    wait_tcp("127.0.0.1", 5432, "postgres")
    wait_tcp("127.0.0.1", 6379, "falkordb")
    wait_tcp("127.0.0.1", 6380, "dragonfly")
    # The embed model needs the most time (load + JIT). 5 min is safe.
    wait_http("http://127.0.0.1:8081/v1/models", "llama-embed", timeout_s=600.0)

    # Hand off to the existing idempotent bootstrap.
    sys.path.insert(0, "/app/src")
    sys.path.insert(0, "/app")
    print("[bootstrap] running scripts.bootstrap", flush=True)
    import runpy
    runpy.run_module("scripts.bootstrap", run_name="__main__")

    # Apply migrations per ADR-017 partitioning:
    #  · person-scoped (001-003) → vm (legacy single-DB; will become
    #    the per-person template once we migrate the fleet)
    #  · platform-scoped (004+)  → vm_platform (shared catalogue DB)
    # Both runs are idempotent — re-running on an already-migrated DB
    # is a no-op via the per-DB vm_meta.migrations_applied ledger.
    print("[migrations] applying person-scoped to vm", flush=True)
    from scripts.migrations.apply import apply_pending
    person_dsn = os.getenv(
        "VM_DATABASE_URL",
        "postgresql://vm:vm@127.0.0.1:5432/vm",
    )
    applied_person = apply_pending(dsn=person_dsn, target="person")
    print(f"[migrations] vm: {applied_person if applied_person else 'none'}", flush=True)

    # vm_platform exists thanks to entrypoint.sh; on a fresh container
    # the role/db was created at initdb time. If the DB is somehow
    # missing (legacy container snapshot from before ADR-017) we
    # surface the error rather than silently skipping — operators
    # need to know they're running against a pre-ADR-017 substrate.
    #
    # Before applying incremental migrations we apply the baseline
    # schema.sql to vm_platform too — migration 005 ALTERs
    # platform.operator (a baseline table), and the resolver reads
    # platform.{operator,binding} + identity.person from vm_platform.
    # The split into person.sql + platform.sql lands in a follow-up;
    # for now schema.sql is idempotent (CREATE IF NOT EXISTS) so the
    # platform DB carrying a few unused tables (credit.facility etc.)
    # is a tolerable transitional state.
    print("[bootstrap] applying baseline schema to vm_platform", flush=True)
    platform_dsn_su = os.getenv(
        "VM_PLATFORM_SUPERUSER_DSN",
        "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
    )
    import psycopg, pathlib
    schema_sql = pathlib.Path("/app/src/vm/db/schema.sql").read_text()
    with psycopg.connect(platform_dsn_su, autocommit=True) as c, c.cursor() as cur:
        cur.execute(schema_sql)
    print("[bootstrap] vm_platform baseline schema applied", flush=True)

    print("[migrations] applying platform-scoped to vm_platform", flush=True)
    platform_dsn = os.getenv(
        "VM_PLATFORM_DATABASE_URL",
        "postgresql://vm:vm@127.0.0.1:5432/vm_platform",
    )
    applied_platform = apply_pending(dsn=platform_dsn, target="platform")
    print(f"[migrations] vm_platform: {applied_platform if applied_platform else 'none'}", flush=True)

    print("[bootstrap] done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
