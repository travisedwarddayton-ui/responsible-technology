"""Phase Underwriting state — operationalises patent §1(b) credit threshold.

Inputs (from claim 1(b)): age (derived from date_of_birth), credit_score
(screening_pgsi_score or external bureau), annual_salary, monthly_rent,
monthly_food_expense, monthly_health_expense.

Output: a `credit.facility` row for the person with the computed
current_limit X plus an initial cash_balance C = 0.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

NodeStatus = Literal["completed", "rejected", "skipped", "not_implemented", "failed"]


class UnderwritingState(TypedDict, total=False):
    # ── Entry ────────────────────────────────────────────────────────────
    workflow_run_id: str
    person_id: str
    trigger: Literal["initial", "user_review", "continuous"]
    actor_id: str | None

    # ── Resolved inputs (filled by collect_inputs node) ─────────────────
    age: int | None
    credit_score: int | None
    annual_salary: float | None
    monthly_rent: float | None
    monthly_food: float | None
    monthly_health: float | None

    # ── Derived intermediates ────────────────────────────────────────────
    monthly_disposable: float | None
    credit_score_multiplier: float | None
    age_floor_pass: bool

    # ── Output ───────────────────────────────────────────────────────────
    computed_threshold: float | None       # X — the credit threshold
    floored_threshold: float | None        # X after min/max floors applied
    previous_threshold: float | None       # for re-underwriting deltas
    facility_id: str | None
    limit_event_id: str | None
    is_initial: bool                       # vs modification per claim 1(c)

    # ── Audit ────────────────────────────────────────────────────────────
    audit_event_ids: list[str]
    step_statuses: dict[str, NodeStatus]
    error: dict[str, Any] | None
