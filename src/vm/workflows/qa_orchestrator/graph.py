"""QA Orchestrator graph — third-order reflection over all QA findings.

    START
      ↓
    load_all_findings
      ↓
    pick_latest_per_target
      ↓
    rank_findings
      ↓
    group_findings
      ↓
    synthesise_priority_plan        (LLM)
      ↓
    emit_priority_report
      ↓
    END

6 nodes. Single LLM call. Produces a markdown priority plan + a
ranked-findings table across every QA target.
"""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from vm.workflows.qa_orchestrator.nodes import (
    emit_priority_report,
    group_findings,
    load_all_findings,
    pick_latest_per_target,
    rank_findings,
    synthesise_priority_plan,
)
from vm.workflows.qa_orchestrator.state import QAOrchestratorState


def build_qa_orchestrator_graph():
    g: StateGraph = StateGraph(QAOrchestratorState)

    g.add_node("load_all_findings",        load_all_findings)
    g.add_node("pick_latest_per_target",   pick_latest_per_target)
    g.add_node("rank_findings",            rank_findings)
    g.add_node("group_findings",           group_findings)
    g.add_node("synthesise_priority_plan", synthesise_priority_plan)
    g.add_node("emit_priority_report",     emit_priority_report)

    g.set_entry_point("load_all_findings")
    g.add_edge("load_all_findings",        "pick_latest_per_target")
    g.add_edge("pick_latest_per_target",   "rank_findings")
    g.add_edge("rank_findings",            "group_findings")
    g.add_edge("group_findings",           "synthesise_priority_plan")
    g.add_edge("synthesise_priority_plan", "emit_priority_report")
    g.add_edge("emit_priority_report",     END)

    return g.compile()


_GRAPH = None


def get_qa_orchestrator_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_qa_orchestrator_graph()
    return _GRAPH
