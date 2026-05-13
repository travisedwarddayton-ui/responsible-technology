"""HTTP-layer tests — 404 on missing event_id, 503 when the feature
flag is off, and `_enabled()` honours the env var.

Uses FastAPI's TestClient (no uvicorn) so the test asserts the routing
+ error-mapping logic without depending on the running uvicorn process.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from vm.service.api import app
from vm.service.routers.decisions import _enabled


client = TestClient(app)


def test_missing_event_returns_404() -> None:
    r = client.post(
        "/v1/decisions/00000000-0000-0000-0000-000000000000/explain"
    )
    assert r.status_code == 404
    body = r.json()
    detail = body.get("detail")
    # FastAPI wraps our dict detail; either shape is acceptable.
    if isinstance(detail, dict):
        assert detail.get("error") == "EventNotFoundError"
    else:
        assert "not found" in str(detail).lower()


def test_feature_flag_off_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VM_DECISIONS_REPLAY_ENABLED", "0")
    r = client.post(
        "/v1/decisions/00000000-0000-0000-0000-000000000000/explain"
    )
    assert r.status_code == 503
    assert "disabled" in r.text.lower()


def test_enabled_helper_parses_truthiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `_enabled()` helper treats '0', 'false', and '' as off; anything
    else as on. Matches the rest of the codebase's flag-parsing convention."""
    for off in ("0", "false", ""):
        monkeypatch.setenv("VM_DECISIONS_REPLAY_ENABLED", off)
        assert _enabled() is False, f"{off!r} should be off"
    for on in ("1", "true", "yes", "anything-else"):
        monkeypatch.setenv("VM_DECISIONS_REPLAY_ENABLED", on)
        assert _enabled() is True, f"{on!r} should be on"
