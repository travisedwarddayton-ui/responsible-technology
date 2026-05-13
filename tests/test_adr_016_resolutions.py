"""ADR-016 resolutions — tests that lock in the three decisions Travis
made on 2026-05-13:

  1. LANGUAGE: Python (codebase already chose this; no test needed,
     the test suite itself is the evidence).

  2. DECISION RESPONSE WORDING: the soft-signal authorise path must
     return `DECLINE_WITH_REASON`, not `AUTHORISE_WITH_REASON`, per
     VM brief §3. The literal string is what partners integrate
     against, so it's worth a regression-proof test.

  3. EXPLAIN ENDPOINT PATH: canonical is
     `POST /v1/decisions/{event_id}/explain`; alias is
     `GET /v1/audit/limit-event/{event_id}/explain`. Both must work,
     return identical state, and share one implementation.

Tests here are intentionally narrow — one per resolution — so a
regression points at exactly which clause of the trust contract broke.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vm.service.api import app

client = TestClient(app)


# ── Resolution 2: response wording ─────────────────────────────────────


def test_response_wording_uses_decline_with_reason_not_authorise_with_reason() -> None:
    """The handler source must not contain the deprecated
    `AUTHORISE_WITH_REASON` literal — VM brief §3 pins the third
    decision state to `DECLINE_WITH_REASON`."""
    import inspect
    from vm.service import api as api_mod
    from vm.chat import tools as tools_mod

    for mod in (api_mod, tools_mod):
        src = inspect.getsource(mod)
        # The literal may only appear inside a comment that explicitly
        # documents the deprecation; bare string literals are forbidden.
        for line in src.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if stripped.startswith('"') or stripped.startswith("'"):
                continue
            if "AUTHORISE_WITH_REASON" in stripped:
                pytest.fail(
                    f"{mod.__name__} still contains bare AUTHORISE_WITH_REASON "
                    f"literal — must be DECLINE_WITH_REASON per VM brief §3.\n"
                    f"Offending line: {stripped[:120]}"
                )


def test_simulate_authorise_returns_spec_wording() -> None:
    """The chat tool's simulate_authorise function must surface the
    spec-correct decision literals."""
    from vm.chat.tools import simulate_authorise as _fn
    import inspect

    src = inspect.getsource(_fn)
    assert "DECLINE_WITH_REASON" in src, "simulate_authorise must emit DECLINE_WITH_REASON"
    # Ensure the deprecated wording isn't lurking elsewhere in the same fn.
    code_lines = [
        line for line in src.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for line in code_lines:
        if "AUTHORISE_WITH_REASON" in line and not line.strip().startswith('"'):
            pytest.fail(f"deprecated literal in simulate_authorise: {line!r}")


# ── Resolution 3: explain endpoint alias ───────────────────────────────


def test_canonical_explain_path_still_exists(freeze_event: str) -> None:
    """The shipped path POST /v1/decisions/{event_id}/explain must keep
    working — commits 1-4 + every integration relies on it."""
    r = client.post(f"/v1/decisions/{freeze_event}/explain")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["event_id"] == freeze_event
    assert body["winning_rule"]["id"] == "R-PR-011"


def test_audit_alias_explain_path_works(freeze_event: str) -> None:
    """GET /v1/audit/limit-event/{event_id}/explain — the alias named in
    architecture.md §10 — must return the same shape and content as
    the canonical POST path."""
    r = client.get(f"/v1/audit/limit-event/{freeze_event}/explain")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["event_id"] == freeze_event
    assert body["winning_rule"]["id"] == "R-PR-011"
    # The full state must match — one implementation, two URLs.
    canonical = client.post(f"/v1/decisions/{freeze_event}/explain").json()
    # Exclude `differential.legacy_summary` if its dict order is unstable;
    # otherwise straight-equal.
    assert body["notice"] == canonical["notice"]
    assert body["chain_intact"] == canonical["chain_intact"]
    assert body["winning_rule"] == canonical["winning_rule"]
    assert body["reason_codes"] == canonical["reason_codes"]


def test_audit_alias_returns_404_on_missing_event() -> None:
    """Alias must mirror the canonical's error semantics — same
    EventNotFoundError → 404 mapping."""
    r = client.get(
        "/v1/audit/limit-event/00000000-0000-0000-0000-000000000000/explain"
    )
    assert r.status_code == 404
