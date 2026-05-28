"""QA Orchestrator state — reads :QAFinding nodes from FalkorDB and
synthesises a prioritised refinement plan across all targets.

This is the meta-meta-graph: it operates on the OUTPUTS of the QA
graphs (which themselves operate on the workflow graphs), giving a
three-level reflection: code → QA → orchestrator.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict


# Severity ordering for ranking findings.
SeverityLevel = Literal["P0", "P1", "P2", "P3"]


class RankedFinding(TypedDict, total=False):
    target: str
    qa_run_id: str
    node_name: str
    check_kind: str
    verdict: str
    detail: str
    evidence: dict[str, Any]
    severity: SeverityLevel
    severity_score: int       # 0-100; higher = more urgent


class QAOrchestratorState(TypedDict, total=False):
    # Entry
    orchestrator_run_id: str
    targets_filter: list[str] | None      # None = all targets
    only_latest_per_target: bool          # default True

    # Discovery
    raw_findings: list[dict[str, Any]]    # every :QAFinding pulled
    target_run_index: dict[str, str]      # {target: latest_qa_run_id}

    # Ranking
    ranked_findings: list[RankedFinding]
    severity_distribution: dict[str, int]  # {"P0": N, ...}

    # Grouping
    findings_by_target:  dict[str, list[RankedFinding]]
    findings_by_node:    dict[str, list[RankedFinding]]
    findings_by_kind:    dict[str, list[RankedFinding]]

    # Synthesis
    priority_plan_md: str | None
    report_path: str | None

    error: dict[str, Any] | None
