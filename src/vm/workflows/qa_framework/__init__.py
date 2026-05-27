"""Generic QA-graph framework — Phase A, Phase B (and future phases)
all consume this. Per-phase QA = one QATarget instance + build_qa_graph(target).
"""

from vm.workflows.qa_framework.graph import build_qa_graph
from vm.workflows.qa_framework.state import CheckFinding, QAState
from vm.workflows.qa_framework.target import QATarget

__all__ = ["build_qa_graph", "QAState", "QATarget", "CheckFinding"]
