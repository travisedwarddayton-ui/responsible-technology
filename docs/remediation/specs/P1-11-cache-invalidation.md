---
spec_id: P1-11
gap_section: "P-5: PL4 cache invalidation (Dragonfly pub/sub + bloom)"
priority: P1
item_type: code_proposal
affected_files:
  - src/vm/features/cache.py
  - src/vm/governor/nodes/effects.py
  - src/vm/service/auth.py
  - src/vm/governor/denylist.py
affected_tests:
  - tests/test_cache_invalidation.py   # NEW
  - tests/test_denylist_bloom.py       # NEW
blocked_by: []
---

# P1-11 — Cache invalidation (limit_event pub/sub + binding denylist bloom)

## Problem

Spec PL4 demands: "every `credit.limit_event` publishes to a Redis
pub/sub channel; all gateway nodes evict that person_id within ~5 ms"
AND "a revocation list bloom filter sits in front of every gateway
node so a revoked binding fails closed even during a Redis outage."
Implementation has neither. Feature cache exists (DragonflyDB) but is
not invalidated; binding denylist is env-var driven, not per-binding
propagated.

## Change-list

### Edit 1 — `src/vm/features/cache.py`

Add `subscribe_to_invalidations(channel='vm.cache.invalidate')` that
listens on Dragonfly pub/sub and evicts `feature_cache:{person_id}:*`
keys on receipt. Background thread on `FeatureCache.__init__`.

### Edit 2 — `src/vm/governor/nodes/effects.py`

After `commit_effects` writes a `credit.limit_event`, PUBLISH
`vm.cache.invalidate` channel with payload `{"person_id": "<uuid>"}`.

### Edit 3 — `src/vm/governor/denylist.py`

Replace the env-var-only implementation with:
- Layer 1: in-memory `BloomFilter` (pybloomfiltermmap3 or pure-Python)
  loaded from a Redis SET `vm.denylist.bindings` at startup +
  refreshed every 5s.
- Layer 2: Redis SET membership check (authoritative) for cache
  misses / suspected matches.
- Layer 3: env-var override remains, takes precedence.

### Edit 4 — `src/vm/service/auth.py`

`revoke_binding(binding_id)` now also `SADD`s the binding_id to
`vm.denylist.bindings`. Existing PG state update is preserved.

## Acceptance criteria

1. After `governor.compute_effects` writes a limit_event, the feature
   cache key for that person_id is evicted within 100 ms on a separate
   gateway node.
2. After `auth.revoke_binding`, subsequent calls to `_principal()`
   return 401 even before the PG read (bloom-filter hit).
3. With Dragonfly DOWN, `revoke_binding` followed by a re-auth still
   denies (in-memory bloom + last-known SET copy).
4. Bloom filter false-positive rate ≤ 0.001 at 10k revoked bindings.

## Invariants

- I1. `vm.governor.denylist.is_denied(binding_id)` is a strict
  superset of its prior behaviour (anything env-var-denied is still
  denied).
- I2. Pub/sub message loss does NOT permit stale credit limits —
  the cache has a 60s TTL fallback so even silent loss converges.
- I3. `tests/test_decision_corpus_invariant.py` continues to pass.

## New tests

- `tests/test_cache_invalidation.py` — publish on channel; assert key
  evicted on subscriber side; uses a real fakeredis or in-memory pub/sub.
- `tests/test_denylist_bloom.py` — bloom + SET + env-var precedence;
  false-positive rate; Dragonfly-down fallback.

## Rollback

Revert all four files; bloom dependency stays in pyproject (no harm).

## Risks

- **R1.** Pub/sub subscribe thread leak if `FeatureCache` is instantiated
  per-request. Mitigation: module-level singleton, same as `_features`
  in `api.py`.
- **R2.** Bloom false-negative is the security risk (passes a revoked
  binding). Layer 2 (Redis SET) catches it; only matters if Redis is
  unreachable, in which case Layer 3 (env-var) is the lever.
- **R3.** Memory: pybloomfiltermmap3 is mmap-backed; check fit on the
  smallest gateway node.
