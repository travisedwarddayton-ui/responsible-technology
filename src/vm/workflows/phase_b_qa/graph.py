"""Phase B QA — thin wrapper around qa_framework with Phase B target."""

from __future__ import annotations

from vm.workflows.phase_b_qa.expectations import PHASE_B_TARGET
from vm.workflows.qa_framework.graph import build_qa_graph


_QA_GRAPH = None


def build_phase_b_qa_graph():
    return build_qa_graph(PHASE_B_TARGET)


def get_phase_b_qa_graph():
    global _QA_GRAPH
    if _QA_GRAPH is None:
        _QA_GRAPH = build_phase_b_qa_graph()
    return _QA_GRAPH
