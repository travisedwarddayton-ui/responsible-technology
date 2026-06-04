"""Remediation LangGraph — drives gap-closure work from docs/gap-analysis.md.

Per docs/remediation-langgraph-design.md. Engineering specs are INPUT to
the graph (loaded from docs/remediation/specs/), not drafted inside it —
this respects the project's no_api_self_calls rule. The graph parses
the gap analysis, classifies WorkItems, routes by item_type, verifies
under invariants, and records audit events into audit.event_log via the
same hash chain as production decisions.
"""

from vm.workflows.remediation.state import RemediationState, WorkItem

__all__ = ["build_remediation_graph", "RemediationState", "WorkItem"]


def build_remediation_graph(*, with_checkpointer: bool = False):
    """Lazy passthrough — keeps the package importable without langgraph
    installed (the parser/classifier/prioritizer modules work standalone)."""
    from vm.workflows.remediation.graph import (
        build_remediation_graph as _build,
    )
    return _build(with_checkpointer=with_checkpointer)
