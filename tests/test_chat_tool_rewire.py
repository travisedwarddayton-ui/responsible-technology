"""Chat-tool rewire test — `vm.chat.tools.explain_decision` now routes
through the compiled LangGraph (not the legacy Python prototype),
and continues to work even when the HTTP endpoint is dark-launched.

The legacy implementation is preserved as `_legacy_explain_decision`
and is still callable for the differential-check node — but external
callers see the LangGraph-shaped response (with the rendered notice,
replay_mode field, and chain_intact flag the legacy never produced).
"""

from __future__ import annotations

import os

import pytest

import vm.chat.tools as chat_tools


# ── The legacy function still exists under its private name ──────────


def test_legacy_explain_decision_is_still_importable() -> None:
    """The LangGraph's differential_check imports
    `_legacy_explain_decision` from this module. Renaming or deleting
    it would break the trust-contract differential gate."""
    assert hasattr(chat_tools, "_legacy_explain_decision"), (
        "vm.chat.tools._legacy_explain_decision must remain importable "
        "— the LangGraph's differential_check node depends on it."
    )
    assert callable(chat_tools._legacy_explain_decision)


# ── The public chat tool returns the new LangGraph-shaped response ────


def test_public_tool_returns_langgraph_shape(freeze_event: str) -> None:
    """The public `explain_decision` must return a response carrying
    the LangGraph-only fields (notice, replay_mode, chain_intact).
    Asserting those fields exist proves the rewire actually happened
    rather than the legacy still being called."""
    out = chat_tools.explain_decision(freeze_event)

    # Legacy-shaped fields preserved.
    assert "limit_event" in out
    assert "rule" in out
    assert out["rule"].get("id") == "R-PR-011"

    # LangGraph-only fields present — proof of the rewire.
    assert "notice" in out, "rewired tool must include the rendered ECOA notice"
    assert "replay_mode" in out, "rewired tool must surface replay_mode"
    assert "chain_intact" in out, "rewired tool must surface chain_intact"
    assert "differential" in out, "rewired tool must surface differential check"

    # Notice text was rendered by the deterministic renderer, not a
    # legacy f-string — must contain the new renderer's signature
    # phrases ("Rule applied:", the citation block, etc.).
    notice = out["notice"]
    assert "R-PR-011" in notice
    assert "Rule applied:" in notice, (
        "notice does not look like the new renderer's output; rewire "
        "may not have taken effect"
    )

    # Replay-mode honesty: a legacy fixture (no rule_versions_hash)
    # must report best-effort, never byte-identical.
    assert out["replay_mode"] == "best-effort-version-unknown"


# ── Tool keeps working when HTTP endpoint is dark-launched ────────────


def test_chat_tool_bypasses_dark_launch_flag(
    freeze_event: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Setting `VM_DECISIONS_REPLAY_ENABLED=0` must NOT disable the
    chat tool — the flag gates the HTTP route only, not internal calls.

    The chat tool is the LLM's interface to the runtime; if the flag
    silently turned it off, the agent would lose its explain capability
    every time we shipped dark to production."""
    monkeypatch.setenv("VM_DECISIONS_REPLAY_ENABLED", "0")

    out = chat_tools.explain_decision(freeze_event)

    # No error, full LangGraph response — the tool ignored the flag.
    assert "error" not in out, (
        f"chat tool incorrectly respected the HTTP flag: {out}"
    )
    assert out.get("chain_intact") is True
    assert out.get("notice")
    assert (out.get("rule") or {}).get("id") == "R-PR-011"


# ── Tool returns {"error": ...} not raises on missing event ──────────


def test_chat_tool_returns_error_dict_on_missing_event() -> None:
    """The LLM tool loop expects errors as dict responses, not
    exceptions. Missing event_ids must return `{"error": "..."}`."""
    out = chat_tools.explain_decision("00000000-0000-0000-0000-000000000000")
    assert "error" in out
    assert "not found" in out["error"].lower()


# ── No infinite recursion: public ↔ legacy don't loop ─────────────────


def test_public_and_legacy_do_not_recurse(freeze_event: str) -> None:
    """Sanity check that calling the public tool doesn't end up
    re-invoking the public tool (which would happen if the LangGraph's
    differential_check accidentally imported the public name instead
    of `_legacy_explain_decision`)."""
    out = chat_tools.explain_decision(freeze_event)
    # If recursion were happening, RecursionError would have crashed
    # the invoke; reaching this assertion is sufficient proof.
    assert out.get("differential", {}).get("agreed") is True
