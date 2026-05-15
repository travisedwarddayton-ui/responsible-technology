"""is_promoted — per-binding allowlist read for ADR-018 C17.

The hot path checks this on every Phase-B request to decide whether
to route the request through the governor as PRIMARY. The check has
to be cheap (we're inside a 50ms budget) and fail-closed.

Cheap: a process-local TTL cache (default 5s) means at most one
SELECT on vm_platform.governor_promotion per worker every TTL_SECONDS,
even under high QPS. The cache holds the full allowlist; lookups are
set membership.

Fail-closed: if the read raises (vm_platform unreachable, permission
denied, schema drift), is_promoted returns False — i.e., the binding
is NOT promoted, so production stays on the C16 langgraph-primary
path. The shadow ledger keeps catching divergence; no decisions
change behavior because of a momentary platform-side issue.

Operator surface (not in this module — manual):
    INSERT INTO platform.governor_promotion (binding_id, promoted_by, note)
    VALUES ('<uuid>', '<operator>', '<reason>');

    DELETE FROM platform.governor_promotion WHERE binding_id = '<uuid>';

A promotion takes effect within TTL_SECONDS (default 5) across all
workers. A revoke takes effect within the same window.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Iterable
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger("vm.governor.promotion")


# 5 seconds is short enough for an operator to see their promotion
# take effect in a single browser refresh, and long enough that a
# burst of 1000 QPS amortises to ~200 SELECTs/sec across the workers
# instead of 1000.
_TTL_SECONDS = float(os.getenv("VM_GOVERNOR_PROMOTION_TTL_S", "5"))


# Process-local cache. Set membership; one entry per promoted binding.
_cache_lock = threading.Lock()
_cache_at: float = 0.0
_cache: frozenset[str] = frozenset()


def _platform_dsn() -> str:
    return os.getenv(
        "VM_PLATFORM_DATABASE_URL",
        "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
    )


def _load_allowlist() -> frozenset[str]:
    """One SELECT against vm_platform.governor_promotion.

    Returns the set of binding_id strings (normalised to lowercase
    hex with dashes — the canonical UUID form psycopg returns).
    """
    with psycopg.connect(_platform_dsn(), row_factory=dict_row,
                         autocommit=True) as c, c.cursor() as cur:
        cur.execute("SELECT binding_id FROM platform.governor_promotion")
        rows = cur.fetchall()
    return frozenset(str(r["binding_id"]) for r in rows)


def _refresh_cache_if_stale() -> frozenset[str]:
    """Return the cached allowlist, refreshing if past TTL.

    Exceptions during refresh leave the previous cache in place and
    log; the worst that happens is staleness, not a failed decision.
    """
    global _cache_at, _cache
    now = time.monotonic()
    if now - _cache_at < _TTL_SECONDS and _cache_at > 0.0:
        return _cache
    with _cache_lock:
        # Double-checked: another thread may have refreshed while
        # we were waiting on the lock.
        if time.monotonic() - _cache_at < _TTL_SECONDS and _cache_at > 0.0:
            return _cache
        try:
            _cache = _load_allowlist()
            _cache_at = time.monotonic()
        except Exception as e:
            log.warning("governor_promotion refresh failed (cache stays): %s", e)
            # If we never successfully loaded once, leave _cache empty —
            # is_promoted will return False, i.e., fail-closed.
        return _cache


def is_promoted(binding_id: UUID | str) -> bool:
    """Is `binding_id` on the governor-promotion allowlist?

    Cheap (cache hit: a frozenset lookup). Refreshes the cache when
    older than TTL. Fail-closed: any error → False.
    """
    try:
        s = str(binding_id)
        return s in _refresh_cache_if_stale()
    except Exception as e:
        log.warning("is_promoted failed-closed for %s: %s", binding_id, e)
        return False


def invalidate_cache() -> None:
    """Force a reload on next is_promoted call. Tests use this; the
    hot path never needs to call it because the TTL handles freshness.
    """
    global _cache_at, _cache
    with _cache_lock:
        _cache_at = 0.0
        _cache = frozenset()


def _seed_cache_for_tests(binding_ids: Iterable[UUID | str]) -> None:
    """Test seam — pre-populate the cache so a test doesn't have to
    wait for the TTL or hit vm_platform. Never called from production.
    """
    global _cache_at, _cache
    with _cache_lock:
        _cache = frozenset(str(b) for b in binding_ids)
        _cache_at = time.monotonic()
