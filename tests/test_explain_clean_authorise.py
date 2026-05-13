"""Clean-authorise tests — a decision with no winning rule should
produce the short-form notice, not a malformed adverse-action one.

This proves the renderer's branch for `winning_rule.id is falsy and
change_type is not adverse-action` doesn't accidentally fall through
into the long-form template (which would produce 'Rule applied:
unknown' / 'unknown' citations etc., scary to a regulator).
"""

from __future__ import annotations

from vm.decisions.explain import get_explain_graph


def test_clean_authorise_short_form(clean_authorise_event: str) -> None:
    out = dict(get_explain_graph().invoke({"event_id": clean_authorise_event}))

    assert out["chain_intact"] is True
    assert out["winning_rule"] == {}  # NULL rule_id → empty winner
    assert out["contributing_rules"] == []

    notice = out["notice"]
    assert "no adverse action" in notice.lower(), (
        f"clean-authorise event should produce the short-form notice; got:\n{notice}"
    )
    # The long-form 'Rule applied: ...' header must NOT appear.
    assert "Rule applied:" not in notice
    # And 'unknown' must not appear — the short form has no placeholders.
    assert "unknown" not in notice.lower()
