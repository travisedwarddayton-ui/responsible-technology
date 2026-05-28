"""Generic QA-graph builder. Compile once per QATarget; reuse forever."""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from vm.workflows.qa_framework.checks import (
    discover_code_surface,
    discover_external_integrations,
    make_discover_db_schema,
    make_load_target_graph_descriptor,
    make_run_per_node_checks,
    score_fidelity,
    synthesise_findings,
)
from vm.workflows.qa_framework.persistence import (
    emit_qa_report,
    persist_findings_to_falkordb,
)
from vm.workflows.qa_framework.refine import derive_refinement_plan
from vm.workflows.qa_framework.state import QAState
from vm.workflows.qa_framework.target import QATarget


def build_qa_graph(target: QATarget):
    g: StateGraph = StateGraph(QAState)

    g.add_node("load_target_graph_descriptor",  make_load_target_graph_descriptor(target))
    g.add_node("discover_db_schema",            make_discover_db_schema(target))
    g.add_node("discover_code_surface",         discover_code_surface)
    g.add_node("discover_external_integrations", discover_external_integrations)
    g.add_node("run_per_node_checks",           make_run_per_node_checks(target))
    g.add_node("synthesise_findings",           synthesise_findings)
    g.add_node("score_fidelity",                score_fidelity)
    g.add_node("derive_refinement_plan",        derive_refinement_plan)
    g.add_node("persist_findings_to_falkordb",  persist_findings_to_falkordb)
    g.add_node("emit_qa_report",                emit_qa_report)

    g.set_entry_point("load_target_graph_descriptor")
    g.add_edge("load_target_graph_descriptor",   "discover_db_schema")
    g.add_edge("discover_db_schema",             "discover_code_surface")
    g.add_edge("discover_code_surface",          "discover_external_integrations")
    g.add_edge("discover_external_integrations", "run_per_node_checks")
    g.add_edge("run_per_node_checks",            "synthesise_findings")
    g.add_edge("synthesise_findings",            "score_fidelity")
    g.add_edge("score_fidelity",                 "derive_refinement_plan")
    g.add_edge("derive_refinement_plan",         "persist_findings_to_falkordb")
    g.add_edge("persist_findings_to_falkordb",   "emit_qa_report")
    g.add_edge("emit_qa_report",                 END)

    return g.compile()
