"""QATarget — per-phase configuration the generic QA framework reads.

Adding a new phase's QA = construct a QATarget instance + call
build_qa_graph(target). No new check logic; the framework is the
constant. The target encodes everything specific:

  - which compiled graph to introspect
  - which DB schemas to probe in information_schema
  - per-node DB-column expectations
  - which nodes are intentionally not_implemented
  - dedupe pairings (for the concurrency check)
  - prefix → module mapping (for the source-resolver checks)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal


# Two valid audit postures per the patent's auditability claim:
#
#   per_node:
#     Every non-synthetic node calls emit_audit/append_event. Fine-grained
#     replayability without any checkpointer dependency. Phase A's posture.
#
#   terminal_with_checkpointer:
#     ONE terminal node calls emit_audit/append_event (the legal record),
#     PLUS the compiled graph has a checkpointer attached so every node's
#     intermediate state lands a row in public.langgraph_checkpoints.
#     Lower per-node overhead, requires the checkpointer to actually be
#     wired. Governor's posture.
AuditPosture = Literal["per_node", "terminal_with_checkpointer"]


@dataclass(frozen=True)
class QATarget:
    """Per-phase QA configuration.

    db_expectations:
      Maps node_name → list of (schema, table, columns_tuple). The QA's
      db_dependency check verifies every (schema, table) is present in
      the live information_schema and every column in the tuple is
      present in that table.

    intentionally_not_implemented:
      Nodes that are designed to fail-closed with a not_implemented
      status because the underlying production code path doesn't yet
      exist. The QA's failure_mode check passes when these nodes emit
      `not_implemented` rather than silently succeeding.

    dedupe_neighbours:
      For each mutating node, the name of its dedupe predecessor (if
      any). The concurrency check uses this to verify single-writer
      semantics — either ON CONFLICT in the SQL or a dedupe sibling
      guards the race.

    node_prefix_to_module:
      Used by the source-resolver to import a node's module given its
      name prefix. E.g. {"a1_": "vm.workflows.phase_a.nodes.a1_kyc"}.
    """
    name: str
    descriptor_fn: Callable[[], dict]
    db_expectations: dict[str, list[tuple[str, str, tuple[str, ...]]]]
    intentionally_not_implemented: frozenset[str]
    dedupe_neighbours: dict[str, str | None]
    node_prefix_to_module: dict[str, str]
    db_schemas_to_probe: tuple[str, ...]
    audit_posture: AuditPosture = "per_node"
    # If audit_posture == "terminal_with_checkpointer", which node is the
    # terminal? The audit_emission check verifies this single node calls
    # the audit primitive AND the graph has a checkpointer attached.
    terminal_audit_node: str | None = None
