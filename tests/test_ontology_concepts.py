"""Commit 6 — the 11 :Concept nodes per ontology-driven-architecture §3.

These tests assert the canonical set of concepts, their outgoing typed
edges, and the rt-i2c-postgres mapping property all landed correctly
in FalkorDB after `scripts.seed_concepts.run()`.

The trust contract here is structural: the agent layer (Layer 3 in
the three-layer stack) reasons ABOUT the concepts via these nodes —
if a concept goes missing, an agent stops being able to ask
'what is a CreditFacility'; if an edge drifts, the regulator-facing
explanation traversal breaks. CI catches both.
"""

from __future__ import annotations

import json
import os

import pytest
from falkordb import FalkorDB


WORKSPACE = os.getenv("VM_WORKSPACE", "responsible-technology")


@pytest.fixture(scope="module")
def graph():
    db = FalkorDB(
        host=os.getenv("VM_FALKOR_HOST", "127.0.0.1"),
        port=int(os.getenv("VM_FALKOR_PORT", "6379")),
    )
    return db.select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))


# Expected canonical set, per docs/ontology-driven-architecture.md §3.1.
EXPECTED_CONCEPTS = {
    "Person", "CreditFacility", "LimitEvent", "Drawdown", "Rule",
    "Feature", "Operator", "Binding", "RiskSignal", "ComplianceCase",
    "Jurisdiction",
}

# ADR-017: each concept declares whether its instances live in the
# shared platform DB (`vm_platform`) or in a per-person database
# (`vm_person_<uuid>`). Person-scoped concepts are crypto-shreddable
# via `DROP DATABASE` (arch §9.3, Right-to-be-forgotten / VM brief
# §6.6 Data Minimisation). Drift on either side is a privacy bug.
EXPECTED_PERSON_SCOPED = {
    "Person", "CreditFacility", "LimitEvent", "Drawdown",
    "Binding", "RiskSignal", "ComplianceCase",
}
EXPECTED_PLATFORM_SCOPED = {
    "Rule", "Feature", "Operator", "Jurisdiction",
}
assert EXPECTED_PERSON_SCOPED | EXPECTED_PLATFORM_SCOPED == EXPECTED_CONCEPTS, (
    "scope sets must partition the canonical 11 — keep this test in sync "
    "with EXPECTED_CONCEPTS above."
)
assert EXPECTED_PERSON_SCOPED & EXPECTED_PLATFORM_SCOPED == set(), (
    "a concept cannot be both person-scoped and platform-scoped; pick one"
)


# Expected typed edges per §3.2. Captured as (source_name, rel,
# target_name) triples — anything in this set must exist; anything not
# in it should NOT exist between :Concept nodes (i.e., extras are
# flagged as drift).
EXPECTED_EDGES = {
    ("Person",         "HOLDS",                  "CreditFacility"),
    ("Person",         "AUTHORISED_AT",          "Binding"),
    ("Person",         "UNDER_REGULATION_OF",    "Jurisdiction"),
    ("CreditFacility", "CHANGED_BY",             "LimitEvent"),
    ("CreditFacility", "DRAWN_VIA",              "Drawdown"),
    ("CreditFacility", "GOVERNED_BY",            "Jurisdiction"),
    ("Drawdown",       "OCCURRED_AT",            "Operator"),
    ("Drawdown",       "CONSUMES",               "CreditFacility"),
    ("Rule",           "READS",                  "Feature"),
    ("Rule",           "MUTATES",                "CreditFacility"),
    ("LimitEvent",     "TRIGGERED_BY",           "Rule"),
    ("Binding",        "FOR",                    "Operator"),
    ("RiskSignal",     "RAISED_AGAINST",         "Person"),
    ("ComplianceCase", "CONCERNS",               "Person"),
    ("Feature",        "DERIVED_FROM",           "Drawdown"),
    ("Feature",        "DERIVED_FROM",           "LimitEvent"),
    ("Feature",        "DERIVED_FROM",           "RiskSignal"),
}


# ── Nodes ───────────────────────────────────────────────────────────────


def test_all_eleven_concept_nodes_exist(graph) -> None:
    """The 11 canonical concept names per §3.1 are present."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws RETURN c.name AS name",
        {"ws": WORKSPACE},
    )
    found = {row[0] for row in res.result_set}
    missing = EXPECTED_CONCEPTS - found
    assert not missing, f"missing canonical :Concept nodes: {sorted(missing)}"


def test_no_extra_concept_nodes(graph) -> None:
    """No drift — if a concept is added in YAML, it MUST be added to the
    EXPECTED_CONCEPTS set in this test too. Catches accidental adds."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws RETURN c.name AS name",
        {"ws": WORKSPACE},
    )
    found = {row[0] for row in res.result_set}
    extra = found - EXPECTED_CONCEPTS
    assert not extra, (
        f"extra :Concept nodes present that this test doesn't know about: "
        f"{sorted(extra)} — add them to EXPECTED_CONCEPTS if intentional."
    )


def test_every_concept_has_description_and_mappings(graph) -> None:
    """Each :Concept must carry a non-empty description AND a mappings
    JSON object containing at least the rt-i2c-postgres substrate key."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws "
        "RETURN c.name AS name, c.description AS description, c.mappings AS mappings",
        {"ws": WORKSPACE},
    )
    failures: list[str] = []
    for name, desc, mappings_raw in res.result_set:
        if not desc or len(desc.strip()) < 20:
            failures.append(f"{name}: description missing or trivial")
            continue
        if not mappings_raw:
            failures.append(f"{name}: mappings property is empty")
            continue
        try:
            mappings = json.loads(mappings_raw) if isinstance(mappings_raw, str) else mappings_raw
        except json.JSONDecodeError:
            failures.append(f"{name}: mappings is not valid JSON: {mappings_raw!r}")
            continue
        if "rt-i2c-postgres" not in (mappings or {}):
            failures.append(
                f"{name}: mappings missing required 'rt-i2c-postgres' substrate key; "
                f"got keys: {sorted((mappings or {}).keys())}"
            )
    assert not failures, "concept-property failures:\n  " + "\n  ".join(failures)


# ── Edges ───────────────────────────────────────────────────────────────


def _all_concept_edges(graph) -> set[tuple[str, str, str]]:
    """Materialise every (src, rel, dst) triple between :Concept nodes."""
    res = graph.query(
        "MATCH (a:Concept)-[r]->(b:Concept) "
        "WHERE a.workspace = $ws AND b.workspace = $ws "
        "RETURN a.name AS src, type(r) AS rel, b.name AS dst",
        {"ws": WORKSPACE},
    )
    return {(row[0], row[1], row[2]) for row in res.result_set}


def test_all_expected_edges_exist(graph) -> None:
    actual = _all_concept_edges(graph)
    missing = EXPECTED_EDGES - actual
    assert not missing, (
        f"missing canonical :Concept→:Concept edges:\n  "
        + "\n  ".join(f"({s})-[:{r}]->({d})" for s, r, d in sorted(missing))
    )


def test_no_unexpected_concept_edges(graph) -> None:
    """A new edge in YAML must be reflected here. Catches drift."""
    actual = _all_concept_edges(graph)
    extra = actual - EXPECTED_EDGES
    # `:Workspace-[:CONTAINS]->:Concept` does NOT show up in this set
    # because we filter by `(:Concept)-[r]->(:Concept)`. Anything that
    # surfaces here is a genuine surprise.
    assert not extra, (
        f"unexpected :Concept→:Concept edges not in EXPECTED_EDGES:\n  "
        + "\n  ".join(f"({s})-[:{r}]->({d})" for s, r, d in sorted(extra))
    )


# ── ADR-017: per-person database partitioning ──────────────────────────


def test_every_concept_declares_scope(graph) -> None:
    """ADR-017: every :Concept must carry a non-null scope of
    'person' or 'platform'. A missing scope means the agent layer
    cannot tell which substrate database to route to — that's a
    routing bug waiting to corrupt cross-person data."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws "
        "RETURN c.name AS name, c.scope AS scope",
        {"ws": WORKSPACE},
    )
    failures: list[str] = []
    for name, scope in res.result_set:
        if scope not in {"person", "platform"}:
            failures.append(f"{name}: scope is {scope!r}, expected 'person' or 'platform'")
    assert not failures, "scope-declaration failures:\n  " + "\n  ".join(failures)


def test_person_scoped_concepts_match_adr017(graph) -> None:
    """The 7 person-scoped concepts per ADR-017 are exactly the ones
    whose instances live in `vm_person_<uuid>` databases. Adding a
    new person-scoped concept WITHOUT updating the per-person
    migration runner would silently strand the data."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws AND c.scope = 'person' "
        "RETURN c.name AS name",
        {"ws": WORKSPACE},
    )
    found = {row[0] for row in res.result_set}
    assert found == EXPECTED_PERSON_SCOPED, (
        f"person-scoped concept drift:\n"
        f"  missing: {sorted(EXPECTED_PERSON_SCOPED - found)}\n"
        f"  extra:   {sorted(found - EXPECTED_PERSON_SCOPED)}"
    )


def test_platform_scoped_concepts_match_adr017(graph) -> None:
    """The 4 platform-scoped concepts per ADR-017 are exactly the
    shared-catalogue rows (Rule library, Feature catalogue, Operator
    registry, Jurisdiction registry). These are NOT replicated per
    person — that would explode write-amplification and make rule
    updates non-atomic."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws AND c.scope = 'platform' "
        "RETURN c.name AS name",
        {"ws": WORKSPACE},
    )
    found = {row[0] for row in res.result_set}
    assert found == EXPECTED_PLATFORM_SCOPED, (
        f"platform-scoped concept drift:\n"
        f"  missing: {sorted(EXPECTED_PLATFORM_SCOPED - found)}\n"
        f"  extra:   {sorted(found - EXPECTED_PLATFORM_SCOPED)}"
    )


def test_mappings_database_field_matches_scope(graph) -> None:
    """ADR-017 contract: scope 'person' ⇒ mappings.rt-i2c-postgres.database
    must be the template `vm_person_${person_id}`; scope 'platform' ⇒
    database must be the literal `vm_platform`. The PersonRouter reads
    this resolver pattern at request time to pick the right connection."""
    res = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws "
        "RETURN c.name AS name, c.scope AS scope, c.mappings AS mappings",
        {"ws": WORKSPACE},
    )
    failures: list[str] = []
    for name, scope, mappings_raw in res.result_set:
        mappings = json.loads(mappings_raw) if isinstance(mappings_raw, str) else mappings_raw
        pg = (mappings or {}).get("rt-i2c-postgres") or {}
        db = pg.get("database")
        if scope == "person":
            if db != "vm_person_${person_id}":
                failures.append(
                    f"{name} is person-scoped but mappings.rt-i2c-postgres.database "
                    f"is {db!r}; expected 'vm_person_${{person_id}}'"
                )
        elif scope == "platform":
            if db != "vm_platform":
                failures.append(
                    f"{name} is platform-scoped but mappings.rt-i2c-postgres.database "
                    f"is {db!r}; expected 'vm_platform'"
                )
    assert not failures, "database-routing failures:\n  " + "\n  ".join(failures)


# ── Re-seed idempotency ─────────────────────────────────────────────────


def test_re_seeding_is_idempotent(graph) -> None:
    """Running seed_concepts.run() twice on a populated graph must
    leave the node + edge counts unchanged. MERGEs throughout."""
    before_nodes = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws RETURN count(c)",
        {"ws": WORKSPACE},
    ).result_set[0][0]
    before_edges = len(_all_concept_edges(graph))

    from scripts import seed_concepts
    seed_concepts.run(graph=graph, workspace=WORKSPACE)

    after_nodes = graph.query(
        "MATCH (c:Concept) WHERE c.workspace = $ws RETURN count(c)",
        {"ws": WORKSPACE},
    ).result_set[0][0]
    after_edges = len(_all_concept_edges(graph))

    assert before_nodes == after_nodes == 11, (
        f"node count drift on re-seed: before={before_nodes} after={after_nodes}"
    )
    assert before_edges == after_edges == len(EXPECTED_EDGES), (
        f"edge count drift on re-seed: before={before_edges} after={after_edges}"
    )
