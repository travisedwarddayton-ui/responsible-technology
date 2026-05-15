"""Six loader nodes — populate the LOADED region of GovernorState.

Each loader is a fail-closed pure function `GovernorState → GovernorState`.
Loaders run inside `scoped_dsn(vm_person_<uuid>)` set by the entry adapter,
so per-person reads (identity, facility, compliance) target the right DB
without each node knowing about routing. Platform-scoped reads (rules,
bindings) reach for vm_platform explicitly.

These are NEW implementations, not delegations to vm.evaluator. The
divergence ledger between the governor and the Evaluator is meaningful
because both sides independently query the same source tables.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import psycopg
from psycopg.rows import dict_row

from vm.compliance import with_purpose
from vm.db import cursor
from vm.features.cache import FeatureCache
from vm.features.catalog import FEATURE_CATALOG
from vm.governor.state import GovernorState

log = logging.getLogger("vm.governor.loaders")


class LoaderError(RuntimeError):
    """A loader could not satisfy its postcondition. Each loader maps a
    specific failure mode to a distinct subclass-or-message so the
    entry adapter can return the right error code."""


# Platform reads (rules, bindings) come from vm_platform; per-person
# reads use whatever DSN scoped_dsn() has set.
PLATFORM_DSN = os.getenv(
    "VM_PLATFORM_DATABASE_URL",
    "postgresql://vm_app:vm_app@127.0.0.1:5432/vm_platform",
)


def _platform_conn():
    """vm_platform connection — read-only by convention here."""
    return psycopg.connect(PLATFORM_DSN, row_factory=dict_row, autocommit=False)


# ── 1. load_person ──────────────────────────────────────────────────────


def load_person(state: GovernorState) -> GovernorState:
    """Read `identity.person` + derived flags (age, sanctions, PEP).

    Purpose-bound (`consumer_credit_decision`) — RLS § 6.2 requires
    every identity.person read to set the GUC. Matches what
    vm.evaluator does today; the governor is honest about this
    binding even though we wrote the row through vm SUPERUSER.
    """
    person_id = state.get("person_id")
    if not person_id:
        raise LoaderError("load_person: state.person_id missing")

    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        cur.execute(
            "SELECT person_id, jurisdiction_code, kyc_status, kyc_tier, "
            "       kyc_expires_at, pep_flag, sanctions_flag, "
            "       self_excluded_until, screening_pgsi_score, "
            "       screening_sogs_score, safeguarding_alert, "
            "       self_disclosed_financial_concern, "
            "       extract(year from age(date_of_birth))::int AS age "
            "FROM identity.person WHERE person_id = %s",
            (person_id,),
        )
        row = cur.fetchone()
    if not row:
        raise LoaderError(f"load_person: no identity.person for {person_id}")
    person = dict(row)
    # Resolve effective jurisdiction (override > person's jurisdiction).
    jurisdiction = state.get("jurisdiction_override") or person.get("jurisdiction_code")
    return {"person": person, "jurisdiction": jurisdiction}


# ── 2. load_facility ────────────────────────────────────────────────────


def load_facility(state: GovernorState) -> GovernorState:
    """Read the most-recent active `credit.facility` for the person.

    Defence-in-depth: this loader requires that load_person already
    landed (so we KNOW the person exists) — otherwise a non-registered
    person could surface a missing-facility error that's actually
    a missing-person error.
    """
    if "person" not in state:
        raise LoaderError("load_facility: load_person must run first")

    person_id = state["person_id"]
    with cursor() as cur:
        cur.execute(
            "SELECT facility_id, person_id, current_limit, available_credit, "
            "       outstanding_balance, utilisation_pct, "
            "       affordability_score, status, currency, originated_at "
            "FROM credit.facility "
            "WHERE person_id = %s AND status NOT IN ('closed') "
            "ORDER BY originated_at DESC LIMIT 1",
            (person_id,),
        )
        row = cur.fetchone()
    if not row:
        raise LoaderError(f"load_facility: no active credit.facility for {person_id}")
    return {"facility": dict(row)}


# ── 3. load_features ────────────────────────────────────────────────────


def load_features(state: GovernorState) -> GovernorState:
    """Pull every feature the loaded rule set might read.

    Rules express their feature needs via the `feature.<name>` paths
    listed in their `reads` tuple. We mget all of them in one
    DragonflyDB round-trip. Missing features come back as None;
    the rule predicate handles null-safety.

    Runs AFTER load_rules so we know which features to fetch — the
    graph topology enforces this ordering.
    """
    if "rules" not in state:
        raise LoaderError("load_features: load_rules must run first")

    feat_names: set[str] = set()
    for r in state["rules"]:
        for path in r.get("reads") or ():
            if path.startswith("feature."):
                feat_names.add(path.split(".", 1)[1])
    if not feat_names:
        return {"features": {}}

    cache = FeatureCache()
    values = cache.get_many(state["person_id"], sorted(feat_names))
    return {"features": values}


# ── 4. load_rules ───────────────────────────────────────────────────────


def load_rules(state: GovernorState) -> GovernorState:
    """Pull the live :Rule subgraph from FalkorDB for the active
    jurisdiction.

    Fresh independent implementation: the governor reads FalkorDB
    directly with its own Cypher, not via vm.evaluator.loader. Same
    source data, different code path. The structural drift the
    differential ledger catches: scope filtering, status filtering,
    edge walking — bugs in the rule-load path.
    """
    if "jurisdiction" not in state:
        raise LoaderError("load_rules: jurisdiction must be resolved (load_person)")

    workspace = os.getenv("VM_WORKSPACE", "responsible-technology")
    from falkordb import FalkorDB
    db = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "127.0.0.1"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    )
    g = db.select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))

    # Pull active + shadow rules. Shadow rules don't affect the
    # decision but their firings get persisted (clause 5 — shadow
    # logging).
    res = g.query(
        """
        MATCH (r:Rule)
        WHERE r.workspace = $ws AND r.status IN ['active', 'shadow']
        RETURN r.id AS id, r.name AS name, r.tier AS tier,
               r.effect AS effect, r.priority AS priority,
               r.status AS status, r.version AS version,
               r.threshold_provenance AS provenance,
               r.description AS description,
               r.condition_dsl AS condition_dsl,
               r.effect_args AS effect_args
        ORDER BY r.priority DESC, r.id ASC
        """,
        {"ws": workspace},
    )
    cols = [c[1] if isinstance(c, (list, tuple)) else c for c in res.header]
    rule_rows = [
        {col: row[i] for i, col in enumerate(cols)}
        for row in res.result_set
    ]

    rules: list[dict[str, Any]] = []
    for r in rule_rows:
        # Walk the typed edges via three small queries — same shape as
        # vm.evaluator.loader, kept as a freestanding lambda so the
        # governor's loader doesn't import from vm.evaluator.
        def _edge(rel: str) -> tuple[str, ...]:
            sub = g.query(
                "MATCH (rule:Rule {id: $id, workspace: $ws})"
                f"-[:{rel}]->(x) "
                "RETURN coalesce(x.code, x.path, x.name, x.source) AS t",
                {"id": r["id"], "ws": workspace},
            )
            return tuple(sorted(row[0] for row in sub.result_set if row[0]))

        try:
            effect_args = json.loads(r["effect_args"]) if r["effect_args"] else {}
        except Exception:
            effect_args = {}

        rules.append({
            "id":                   r["id"],
            "name":                 r["name"] or "",
            "tier":                 int(r["tier"] or 2),
            "effect":               r["effect"] or "alert",
            "priority":             int(r["priority"] or 0),
            "status":               r["status"] or "active",
            "version":              int(r["version"] or 1),
            "threshold_provenance": r["provenance"] or "",
            "description":          r["description"] or "",
            "condition_dsl":        r["condition_dsl"] or "false",
            "effect_args":          effect_args,
            "reads":                _edge("READS"),
            "carries":              _edge("CARRIES"),
            "cites":                _edge("CITES"),
            "governed_by":          _edge("GOVERNED_BY"),
        })

    # Filter to rules scoped to the active jurisdiction. A rule with
    # NO :GOVERNED_BY edges is "universal" and applies everywhere.
    juris = state["jurisdiction"]
    scoped = [
        r for r in rules
        if not r["governed_by"] or juris in r["governed_by"]
    ]
    return {"rules": scoped}


# ── 5. load_compliance ──────────────────────────────────────────────────


def load_compliance(state: GovernorState) -> GovernorState:
    """Read compliance state — self-exclusion, lawful-basis snapshot.

    For v1 we surface what person + facility already carry: the
    `self_excluded_until` field and the `screening_*` scores. Future
    commits will read affordability assessments and harm signals
    from the rg.* schema once it's seeded.
    """
    if "person" not in state:
        raise LoaderError("load_compliance: load_person must run first")
    person = state["person"]
    return {
        "compliance": {
            "self_excluded_until": person.get("self_excluded_until"),
            "pep_flag":            person.get("pep_flag"),
            "sanctions_flag":      person.get("sanctions_flag"),
            "safeguarding_alert":  person.get("safeguarding_alert"),
            "screening_pgsi":      person.get("screening_pgsi_score"),
            "screening_sogs":      person.get("screening_sogs_score"),
            "self_disclosed_concern":
                person.get("self_disclosed_financial_concern"),
        },
    }


# ── 6. load_bindings ────────────────────────────────────────────────────


def load_bindings(state: GovernorState) -> GovernorState:
    """Pull every active (person, operator) binding from `vm_platform`.

    The propagate node (C19) iterates these for cross-operator
    broadcast. For C15 we just load them so the state shape is
    complete and the propagate stub has something real to read.
    Cross-DB read: bindings live in vm_platform, not in vm_person_<uuid>.
    """
    person_id = state.get("person_id")
    if not person_id:
        raise LoaderError("load_bindings: state.person_id missing")
    with _platform_conn() as c, c.cursor() as cur:
        cur.execute(
            "SELECT b.binding_id, b.operator_id, b.operator_player_id, "
            "       b.per_operator_limit, b.bound_at, b.status, "
            "       o.operator_name, o.operator_type, o.api_endpoint "
            "FROM platform.binding b "
            "JOIN platform.operator o ON o.operator_id = b.operator_id "
            "WHERE b.person_id = %s AND b.status = 'active'",
            (person_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    return {"bindings": rows}
