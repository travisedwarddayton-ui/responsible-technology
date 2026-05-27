"""PatentWorkflow meta-graph — the canonical patent §A→B→C→D as one graph.

Topology:
    START → entry → phase_a → phase_b_prelude → governor → phase_c
                                                                 → phase_d
                                                                 → exit → END

Each phase node delegates to its compiled subgraph (or fails-closed
with not_implemented when the subgraph isn't built yet). Audit rows are
emitted at every phase boundary with the run_id so a single Cypher /
SQL query reconstructs the full end-to-end trace.
"""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from vm.workflows.patent_workflow.nodes import (
    invoke_governor,
    invoke_phase_a,
    invoke_phase_b_prelude,
    invoke_phase_c,
    invoke_phase_d,
    invoke_phase_underwriting,
    patent_workflow_entry,
    patent_workflow_exit,
)
from vm.workflows.patent_workflow.state import PatentWorkflowState


def build_patent_workflow_graph():
    g: StateGraph = StateGraph(PatentWorkflowState)

    g.add_node("entry",                patent_workflow_entry)
    g.add_node("phase_a",              invoke_phase_a)
    g.add_node("phase_underwriting",   invoke_phase_underwriting)
    g.add_node("phase_b_prelude",      invoke_phase_b_prelude)
    g.add_node("phase_b_governor",     invoke_governor)
    g.add_node("phase_c",              invoke_phase_c)
    g.add_node("phase_d",              invoke_phase_d)
    g.add_node("exit",                 patent_workflow_exit)

    g.set_entry_point("entry")
    g.add_edge("entry",              "phase_a")
    g.add_edge("phase_a",            "phase_underwriting")
    g.add_edge("phase_underwriting", "phase_b_prelude")
    g.add_edge("phase_b_prelude",    "phase_b_governor")
    g.add_edge("phase_b_governor",   "phase_c")
    g.add_edge("phase_c",            "phase_d")
    g.add_edge("phase_d",            "exit")
    g.add_edge("exit",               END)

    return g.compile()


_GRAPH = None


def get_patent_workflow_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_patent_workflow_graph()
    return _GRAPH
