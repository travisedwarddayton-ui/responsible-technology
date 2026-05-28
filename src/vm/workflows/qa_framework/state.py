"""Shared QA state — replaces PhaseAQAState with a target-agnostic shape."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

CheckVerdict = Literal["pass", "fail", "unverifiable", "not_applicable"]


class CheckFinding(TypedDict, total=False):
    node_name: str
    check_kind: str
    verdict: CheckVerdict
    detail: str
    evidence: dict[str, Any]


class QAState(TypedDict, total=False):
    target: str                       # "phase_a" | "phase_b" | future
    qa_run_id: str
    started_at: str

    graph_descriptor: dict[str, Any]
    db_schema: dict[str, Any]
    code_surface: dict[str, Any]
    external_integrations: dict[str, Any]

    findings: list[CheckFinding]

    fidelity_score: float | None
    summary: dict[str, int] | None
    refinement_plan_md: str | None
    report_path: str | None

    falkordb_findings_written: int | None

    error: dict[str, Any] | None
