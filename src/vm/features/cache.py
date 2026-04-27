"""DragonflyDB-backed online feature store.

Each (person_id, feature_name) keys a single value. Used by the Tier 2
evaluator to read the current value at decision time. Refreshed by the
projector when upstream events arrive (refresh-on-event semantics).
"""

from __future__ import annotations

import json
import os
from typing import Any
import redis

REDIS_URL = os.getenv("VM_DRAGONFLY_URL", "redis://localhost:6379/0")


def _key(person_id: str, name: str) -> str:
    return f"feature:{person_id}:{name}"


class FeatureCache:
    def __init__(self, url: str = REDIS_URL):
        self._r = redis.Redis.from_url(url, decode_responses=True)

    def get(self, person_id: str, name: str) -> Any:
        raw = self._r.get(_key(person_id, name))
        if raw is None:
            return None
        return json.loads(raw)

    def get_many(self, person_id: str, names: list[str]) -> dict[str, Any]:
        if not names:
            return {}
        keys = [_key(person_id, n) for n in names]
        vals = self._r.mget(keys)
        return {n: (json.loads(v) if v is not None else None) for n, v in zip(names, vals)}

    def set(self, person_id: str, name: str, value: Any, ttl_s: int = 60) -> None:
        k = _key(person_id, name)
        self._r.set(k, json.dumps(value, default=str))
        if ttl_s > 0:
            self._r.expire(k, ttl_s)

    def invalidate(self, person_id: str, name: str | None = None) -> int:
        if name:
            return int(self._r.delete(_key(person_id, name)))
        # delete all features for this person
        deleted = 0
        for k in self._r.scan_iter(match=f"feature:{person_id}:*"):
            deleted += int(self._r.delete(k))
        return deleted

    def health(self) -> bool:
        try:
            return self._r.ping() is True
        except Exception:
            return False
