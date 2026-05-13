"""Chain-integrity gate test — a corrupted `audit.event_log` row must
abort the explain endpoint with HTTP 422, NOT a best-effort 200.

This is the hard gate of the trust contract: we do not render an ECOA
notice off a substrate that can't be verified. The renderer's output
is only meaningful if the audit chain is intact.

The fixture in `conftest.py` snapshots the highest-sequence row,
tampers its `row_hash`, yields the snapshot for verification, then
restores the original hash unconditionally on teardown. Tests are
serial — if you run pytest in parallel mode, exclude this module.
"""

from __future__ import annotations

import pytest

from vm.decisions.errors import ChainIntegrityError
from vm.decisions.explain import get_explain_graph


def test_corrupted_chain_raises_at_node(
    freeze_event: str,
    corrupted_audit_row: dict,
) -> None:
    """At the node level, `verify_chain_integrity` must raise
    `ChainIntegrityError` — it is the gate."""
    graph = get_explain_graph()
    with pytest.raises(ChainIntegrityError) as exc_info:
        graph.invoke({"event_id": freeze_event})

    # The exception carries the list of breaks for the router to surface.
    err = exc_info.value
    assert err.http_status == 422
    assert isinstance(err.breaks, list)
    assert len(err.breaks) >= 1


def test_corrupted_chain_returns_422_at_http_layer(
    freeze_event: str,
    corrupted_audit_row: dict,
) -> None:
    """At the HTTP layer, the same break must surface as 422 with break
    details in the response body."""
    from fastapi.testclient import TestClient

    from vm.service.api import app

    client = TestClient(app, raise_server_exceptions=False)
    r = client.post(f"/v1/decisions/{freeze_event}/explain")

    assert r.status_code == 422, (
        f"expected 422 on corrupted chain, got {r.status_code}: {r.text[:200]}"
    )
    detail = r.json().get("detail", {})
    if isinstance(detail, dict):
        assert detail.get("error") == "ChainIntegrityError"
        assert detail.get("breaks"), "breaks list should be non-empty"
