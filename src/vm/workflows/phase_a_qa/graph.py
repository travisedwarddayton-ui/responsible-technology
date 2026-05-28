"""Phase A QA — thin wrapper around the generic qa_framework."""

from __future__ import annotations

from vm.workflows.phase_a_qa.expectations import PHASE_A_TARGET
from vm.workflows.qa_framework.graph import build_qa_graph


_QA_GRAPH = None


def build_phase_a_qa_graph():
    return build_qa_graph(PHASE_A_TARGET)


def get_phase_a_qa_graph():
    global _QA_GRAPH
    if _QA_GRAPH is None:
        _QA_GRAPH = build_phase_a_qa_graph()
    return _QA_GRAPH
