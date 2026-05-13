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

    # Apply any incremental SQL migrations on top of the baseline schema.
    # Idempotent: re-running on an already-migrated DB is a no-op.
    print("[migrations] applying pending", flush=True)
    from scripts.migrations.apply import apply_pending
    applied = apply_pending()
    print(f"[migrations] applied: {applied if applied else 'none'}", flush=True)

    print("[bootstrap] done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
