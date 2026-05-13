"""PersonRouter — concept-aware connection resolver (ADR-017).

The router is the ONLY place that holds the mapping
`(concept_name, person_id) → connection`. Every request-handling
path that touches data should go through it; that's how purpose
binding becomes a topological property rather than a convention.

Resolution algorithm:

    1. Look up `(:Concept {name: concept_name})` in FalkorDB; read
       `c.scope` ('person' or 'platform') and
       `c.mappings.rt-i2c-postgres.database` (the template).
    2. If scope='platform':       → vm_platform connection.
    3. If scope='person':         require person_id; look up the
                                    person's ACTIVE dbname in
                                    `platform.person_registry`; build
                                    DSN from the template + dbname;
                                    return connection.
    4. Connections are pooled by (dbname) — an LRU cache so we don't
       open one connection per request when the same person is hit
       repeatedly within a session.

What this commit does NOT do (deferred):
    - Async / pgbouncer integration (we open one psycopg connection
      per dbname; fine for v1 traffic, will need pgbouncer at scale).
    - Cross-person batch reads — by design, the router refuses them.
      The platform.person_registry table is the only place where
      cross-person reads are legal.
    - Schema- and table-level filtering — the router gives back a
      connection to the right DATABASE; the application code still
      has to write the right SQL.

Failures fail-closed:
    - Unknown concept            → RoutingError
    - Person-scoped + no person  → RoutingError
    - Forgotten (deleted) person → RoutingError (registry returns None)
    - FalkorDB unreachable       → RoutingError (propagated from query)
"""

from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import urlparse, urlunparse, ParseResult
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from vm.db.registry import (
    PLATFORM_DSN,
    get_person_dbname,
    is_valid_dbname,
)

log = logging.getLogger("vm.router")


class RoutingError(RuntimeError):
    """Raised when the router cannot resolve a (concept, person_id) pair
    to a database connection. Always treated as a fail-closed condition
    by callers — never silently fall through to a default DB."""


# ── Connection-string utilities ────────────────────────────────────────


def _swap_dbname(dsn: str, new_dbname: str) -> str:
    """Return a DSN identical to `dsn` but with the path (= database
    name) replaced by `new_dbname`. Validation of `new_dbname` is the
    caller's job (use registry.is_valid_dbname)."""
    parts: ParseResult = urlparse(dsn)
    return urlunparse(parts._replace(path="/" + new_dbname))


def _person_dsn_for(dbname: str) -> str:
    """Construct a DSN to a specific vm_person_<uuid> database.

    Reuses the `vm_platform` DSN's host / credentials and only swaps
    the database name — so the operator configures one credential set
    in `VM_PLATFORM_DATABASE_URL` and gets per-person routing for free."""
    if not is_valid_dbname(dbname):
        raise RoutingError(
            f"refusing to build a DSN to dbname {dbname!r}: does not "
            "match the vm_person_<32_hex> shape"
        )
    return _swap_dbname(PLATFORM_DSN, dbname)


# ── PersonRouter ────────────────────────────────────────────────────────


class PersonRouter:
    """Concept-aware connection router.

    Construct once at application boot, reuse for the lifetime of the
    process. The router caches `(:Concept.scope, database_template)`
    lookups in-process and opens at most `max_open_dbnames` distinct
    psycopg connections concurrently (LRU eviction).
    """

    # The mapping template uses ${person_id} which we substitute with
    # the per-person dbname produced by the registry. Constant defined
    # so tests can compare deterministically.
    PERSON_DB_TEMPLATE = "vm_person_${person_id}"
    PLATFORM_DB_LITERAL = "vm_platform"

    def __init__(
        self,
        *,
        falkor_host: str | None = None,
        falkor_port: int | None = None,
        falkor_graph: str | None = None,
        workspace: str | None = None,
        max_open_dbnames: int = 32,
    ):
        self._falkor_host = falkor_host  or os.getenv("VM_FALKOR_HOST", "127.0.0.1")
        self._falkor_port = falkor_port  or int(os.getenv("VM_FALKOR_PORT", "6379"))
        self._falkor_graph = falkor_graph or os.getenv("VM_FALKOR_GRAPH", "vm")
        self._workspace    = workspace    or os.getenv("VM_WORKSPACE", "responsible-technology")

        # Cache: concept_name → (scope, database_template) — small (<100
        # entries), updated atomically when a concept appears or scope
        # changes. Re-read on KeyError so seeding mid-process works.
        self._concept_cache: dict[str, tuple[str, str]] = {}

        # LRU pool of psycopg connections, keyed by dbname. Bounded so a
        # caller iterating over N persons doesn't open N TCP connections.
        self._conns: "OrderedDict[str, psycopg.Connection]" = OrderedDict()
        self._max_open_dbnames = max_open_dbnames
        self._lock = threading.RLock()

    # ── Concept lookup ─────────────────────────────────────────────────

    def _falkor(self):
        """Open a FalkorDB connection on each call — cheap, and avoids
        the lifecycle complexity of caching a Redis client across forks."""
        from falkordb import FalkorDB
        db = FalkorDB(host=self._falkor_host, port=self._falkor_port)
        return db.select_graph(self._falkor_graph)

    def _lookup_concept(self, concept_name: str) -> tuple[str, str]:
        """Return (scope, database_template) for a :Concept node.

        Raises RoutingError if the concept is unknown or malformed.
        """
        import json as _json
        cached = self._concept_cache.get(concept_name)
        if cached is not None:
            return cached
        g = self._falkor()
        res = g.query(
            "MATCH (c:Concept {name: $name, workspace: $ws}) "
            "RETURN c.scope AS scope, c.mappings AS mappings",
            {"name": concept_name, "ws": self._workspace},
        )
        rows = res.result_set
        if not rows:
            raise RoutingError(
                f":Concept(name={concept_name!r}, workspace={self._workspace!r}) "
                "not found in FalkorDB; cannot route without an ontology entry."
            )
        scope, mappings_raw = rows[0]
        if scope not in ("person", "platform"):
            raise RoutingError(
                f"Concept {concept_name!r} has scope {scope!r}; expected "
                "'person' or 'platform' (see ADR-017)."
            )
        mappings = (
            _json.loads(mappings_raw) if isinstance(mappings_raw, str)
            else (mappings_raw or {})
        )
        pg = (mappings or {}).get("rt-i2c-postgres") or {}
        template = pg.get("database")
        if not template:
            raise RoutingError(
                f"Concept {concept_name!r} mappings.rt-i2c-postgres.database "
                "is missing; cannot route."
            )
        self._concept_cache[concept_name] = (scope, template)
        return scope, template

    # ── Connection resolution ──────────────────────────────────────────

    def dbname_for(
        self,
        concept_name: str,
        *,
        person_id: UUID | str | None = None,
    ) -> str:
        """Resolve `(concept, person)` to a Postgres database name.

        For platform-scoped concepts, person_id is ignored. For
        person-scoped concepts, person_id is required and must be
        registered + active in platform.person_registry.
        """
        scope, template = self._lookup_concept(concept_name)
        if scope == "platform":
            if template != self.PLATFORM_DB_LITERAL:
                raise RoutingError(
                    f"Concept {concept_name!r} is platform-scoped but its "
                    f"database template is {template!r}; expected "
                    f"{self.PLATFORM_DB_LITERAL!r} (ADR-017 contract)."
                )
            return self.PLATFORM_DB_LITERAL
        # scope == 'person'
        if template != self.PERSON_DB_TEMPLATE:
            raise RoutingError(
                f"Concept {concept_name!r} is person-scoped but its "
                f"database template is {template!r}; expected "
                f"{self.PERSON_DB_TEMPLATE!r} (ADR-017 contract)."
            )
        if person_id is None:
            raise RoutingError(
                f"Concept {concept_name!r} is person-scoped; person_id is "
                "required to route. Caller bug."
            )
        dbname = get_person_dbname(person_id)
        if dbname is None:
            raise RoutingError(
                f"person_id {person_id} is not registered or has been "
                "forgotten (status=deleted). Routing refused."
            )
        return dbname

    @contextmanager
    def connection(
        self,
        concept_name: str,
        *,
        person_id: UUID | str | None = None,
    ) -> Iterator[psycopg.Connection]:
        """Yield a psycopg connection scoped to the right database.

        Commits on clean exit, rolls back on exception. Connection is
        held in the LRU pool for subsequent reuse; eviction closes
        idle connections when the pool exceeds `max_open_dbnames`.
        """
        dbname = self.dbname_for(concept_name, person_id=person_id)
        c = self._acquire(dbname)
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise

    # ── Pool internals ─────────────────────────────────────────────────

    def _acquire(self, dbname: str) -> psycopg.Connection:
        """Get-or-open + LRU-touch the connection for `dbname`."""
        with self._lock:
            c = self._conns.get(dbname)
            if c is not None and not c.closed:
                self._conns.move_to_end(dbname)
                return c
            # Open a fresh connection
            if dbname == self.PLATFORM_DB_LITERAL:
                dsn = PLATFORM_DSN
            else:
                dsn = _person_dsn_for(dbname)
            log.info("PersonRouter: opening connection to %s", dbname)
            c = psycopg.connect(dsn, row_factory=dict_row, autocommit=False)
            self._conns[dbname] = c
            self._conns.move_to_end(dbname)
            self._evict_if_needed()
            return c

    def _evict_if_needed(self) -> None:
        while len(self._conns) > self._max_open_dbnames:
            dbname, c = self._conns.popitem(last=False)
            log.info("PersonRouter: evicting connection to %s", dbname)
            try:
                if not c.closed:
                    c.close()
            except Exception:
                pass

    def close(self) -> None:
        """Close every pooled connection. Idempotent."""
        with self._lock:
            while self._conns:
                _, c = self._conns.popitem(last=False)
                try:
                    if not c.closed:
                        c.close()
                except Exception:
                    pass

    def invalidate_concept_cache(self, concept_name: str | None = None) -> None:
        """Drop the in-process scope cache. Use after a concept seed/reseed.

        Called with `None` clears everything; with a name, clears just that
        concept (for surgical re-fetches in tests)."""
        with self._lock:
            if concept_name is None:
                self._concept_cache.clear()
            else:
                self._concept_cache.pop(concept_name, None)
