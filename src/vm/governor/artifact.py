"""compiled_artifact_id — content-addressed pin over EVERYTHING the
governor's decision could depend on (ADR-018).

The patent's "auditable enforcement" claim requires that a regulator
can pull any decision and reconstruct the exact state at decision
time. credit.limit_event already records the WHO/WHAT/WHY; the
artifact id records the HOW — the exact regulator software state.

Four dimensions fold into the id:

  · rule_versions_hash       (rule_id, version, status) over the live
                              rule set; catches rule deploy events.
  · feature_catalog_hash     over the live FeatureCatalog; catches
                              schema-of-features changes.
  · governor_handler_version semver of the governor code itself;
                              bumped manually on logic changes.
  · schema_version           credit.limit_event schema version;
                              catches migrations that change
                              the durable record format.

Two invocations against the same rule set + feature catalog + handler
version produce the same id. Two invocations across a rule-deploy
produce different ids. A regulator pulling a year-old decision sees
its artifact id and knows exactly which compiled bundle to load.
"""

from __future__ import annotations

import hashlib
from typing import Iterable

# Manual version pin. Bump on any change to nodes/regulators.py logic.
# The migration runner doesn't drive this; the engineer changing the
# logic does. CI's differential-corpus gate catches accidental
# drift — bumping this is what makes a divergence intentional.
GOVERNOR_HANDLER_VERSION = "1.0.0"

# Schema version pin. Bumped when credit.limit_event / audit.event_log
# get migrations that change the durable record format. The migration
# runner is the source of truth for what's deployed; this constant
# is what we PIN INTO the artifact id at decision time. Last migration
# affecting durable decision records: 007_transaction_posted.sql.
SCHEMA_VERSION = "007"


def _canonical_rule_hash(rules: Iterable[dict]) -> str:
    """sha256 over (id, version, status), sorted lex by id.

    Status folds in because a rule moving shadow→active changes the
    decision shape even when the body didn't change. Same canonical
    form the decide-graph's compile_artifact node uses (commit 10),
    so a governor decision and a legacy LIVE-graph decision against
    the same rule set produce the SAME rule_versions_hash —
    structurally comparable across paths.
    """
    h = hashlib.sha256()
    for r in sorted(rules, key=lambda r: r["id"]):
        h.update(f"{r['id']}|{r['version']}|{r['status']}\n".encode())
    return h.hexdigest()


def _feature_catalog_hash() -> str:
    """sha256 over the FeatureCatalog (name + sql + refresh_on tuple).

    Re-computed once per process at first call; the catalog is loaded
    statically at module import in `vm.features.catalog`. A code
    change that adds/removes/renames a feature flips this hash.
    """
    from vm.features.catalog import FEATURE_CATALOG
    h = hashlib.sha256()
    for name in sorted(FEATURE_CATALOG.keys()):
        spec = FEATURE_CATALOG[name]
        # Sort refresh_on so frozenset iteration order doesn't matter.
        refresh = ",".join(sorted(spec.refresh_on))
        h.update(f"{name}|{spec.sql}|{refresh}\n".encode())
    return h.hexdigest()


def compute_compiled_artifact_id(*, rules: Iterable[dict]) -> tuple[str, str]:
    """Return `(artifact_id, rule_versions_hash)`.

    artifact_id format: `gov-{handler}-{schema}:{aggregate_hash16}`
    where aggregate_hash16 is the first 16 hex chars of a sha256 over
    (rule_versions_hash + feature_catalog_hash + handler_version +
    schema_version). The two outer components let an operator
    eyeball-distinguish a deploy from a rule-set change.
    """
    rvh = _canonical_rule_hash(rules)
    fch = _feature_catalog_hash()
    aggregate = hashlib.sha256()
    aggregate.update(rvh.encode() + b"\n")
    aggregate.update(fch.encode() + b"\n")
    aggregate.update(GOVERNOR_HANDLER_VERSION.encode() + b"\n")
    aggregate.update(SCHEMA_VERSION.encode() + b"\n")
    artifact_id = (
        f"gov-{GOVERNOR_HANDLER_VERSION}-s{SCHEMA_VERSION}:"
        f"{aggregate.hexdigest()[:16]}"
    )
    return artifact_id, rvh
