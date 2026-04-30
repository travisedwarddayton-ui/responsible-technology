"""Feature projector — Postgres LISTEN → DragonflyDB.

Subscribes to NOTIFY 'vm_events' and recomputes features whose refresh_on
includes the firing channel. Writes results to FeatureCache.

Run as a separate process per environment:
    python -m vm.features.projector
"""

from __future__ import annotations

import json
import logging
import select
import signal
import sys

import psycopg

from vm.db import conn
from vm.features.catalog import FEATURE_CATALOG, features_to_refresh
from vm.features.cache import FeatureCache

log = logging.getLogger("vm.features.projector")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


def _compute_one(cur, person_id: str, name: str) -> object:
    spec = FEATURE_CATALOG[name]
    cur.execute(spec.sql, {"person_id": person_id})
    row = cur.fetchone()
    return row["v"] if row else None


def refresh_for(channel: str, person_id: str, *, cache: FeatureCache) -> int:
    """Recompute every feature that lists `channel` in refresh_on. Returns count."""
    specs = features_to_refresh(channel)
    if not specs:
        return 0
    with conn() as c, c.cursor() as cur:
        for spec in specs:
            v = _compute_one(cur, person_id, spec.name)
            cache.set(person_id, spec.name, v, ttl_s=spec.ttl_s)
    log.info("refreshed %d features for person %s on %s", len(specs), person_id, channel)
    return len(specs)


def warm_all(person_id: str, *, cache: FeatureCache) -> int:
    """Compute every feature in the catalog for one person (cold start)."""
    with conn() as c, c.cursor() as cur:
        for spec in FEATURE_CATALOG.values():
            v = _compute_one(cur, person_id, spec.name)
            cache.set(person_id, spec.name, v, ttl_s=spec.ttl_s)
    log.info("warmed %d features for person %s", len(FEATURE_CATALOG), person_id)
    return len(FEATURE_CATALOG)


def run_forever(*, cache: FeatureCache | None = None) -> None:
    cache = cache or FeatureCache()
    stop = {"now": False}

    def _on_sig(*_): stop["now"] = True
    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    try:
        with conn() as c:
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute("LISTEN vm_events")
            log.info("listening on Postgres NOTIFY 'vm_events'")
            while not stop["now"]:
                r, _, _ = select.select([c], [], [], 5.0)
                if not r:
                    continue
                c.execute("SELECT 1")  # poll the conn; notifications populate
                for n in c.notifies():
                    try:
                        payload = json.loads(n.payload)
                        channel = payload.get("channel")
                        person_id = payload.get("person_id")
                        if channel and person_id:
                            refresh_for(channel, person_id, cache=cache)
                    except Exception:
                        log.exception("bad notification payload: %r", n.payload)
    except psycopg.errors.AdminShutdown:
        log.warning("postgres is shutting down — projector exiting cleanly")
        sys.exit(0)
    except psycopg.OperationalError as e:
        log.error("postgres connection lost: %s — projector exiting", e)
        sys.exit(1)
    log.info("projector stopping cleanly")


if __name__ == "__main__":
    run_forever()
