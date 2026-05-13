"""Deterministic ECOA Reg B adverse-action notice renderer.

Pure function: same input → same output, byte-identical. No timestamps
inside the rendered text (the surrounding response carries the time);
no random ordering (everything is sorted); no template-engine
placeholders left in (a missing field is rendered as `unknown`, not
`{name}`).

This deterministic guarantee is what makes the renderer safe to
differential-test against the legacy `vm.chat.tools.explain_decision`.
"""

from __future__ import annotations

from typing import Any


def _first_text(rule: dict[str, Any], reason_codes: list[dict[str, Any]]) -> str:
    """Pick the canonical notice text. Prefer the first ReasonCode's
    description; fall back to the rule's description; fall back to the
    rule name. Sorted by reason_code.code so the choice is stable across
    runs even if the FalkorDB query order isn't."""
    if reason_codes:
        first = sorted(reason_codes, key=lambda r: r.get("code") or "")[0]
        text = (first.get("description") or "").strip()
        if text:
            return text
    return (rule.get("description") or rule.get("name") or "").strip() or "no description recorded"


def render_notice(
    *,
    limit_event: dict[str, Any],
    winning_rule: dict[str, Any],
    reason_codes: list[dict[str, Any]],
    citations: list[dict[str, Any]],
    jurisdictions: list[dict[str, Any]],
    feature_snapshot: dict[str, Any],
) -> str:
    """Render the assembled Reg B notice text. Sections in fixed order:

      1. Decision line       — what was decided + reason code
      2. Rule clause         — rule id, name, condition (if disclosable)
      3. Citation chain      — every :Reference reached via CITES
      4. Jurisdictional context
      5. Feature snapshot    — the values that drove the decision

    If no rule fired (clean AUTHORISE), the renderer emits a much
    shorter "no adverse action taken" notice so the same endpoint can
    serve both decline and authorise events.
    """
    change_type = (limit_event.get("change_type") or "").strip()
    reason_code = (limit_event.get("reason_code") or "").strip()

    # Clean-authorise short form.
    if not winning_rule.get("id") and change_type not in {"freeze", "decrease", "revoke", "require_review"}:
        return (
            "No adverse action was taken on this event. The transaction "
            "was authorised under the credit facility's standing limits "
            "with no rule firings."
        )

    # ── 1. Decision line ────────────────────────────────────────────────
    decision_phrase = {
        "freeze":         "Your credit facility was FROZEN.",
        "block_drawdown": "The requested transaction was DECLINED.",
        "decrease":       "Your credit limit was DECREASED.",
        "revoke":         "Your credit facility was REVOKED.",
        "require_review": "Your transaction was held for manual review.",
        "alert":          "An advisory flag was recorded on your account.",
    }.get(change_type, f"Action taken: {change_type or 'unknown'}.")

    lines: list[str] = [decision_phrase]
    if reason_code:
        lines.append(f"Reason code: {reason_code}")
    notice_text = _first_text(winning_rule, reason_codes)
    if notice_text:
        lines.append(f"Reason: {notice_text}")
    lines.append("")

    # ── 2. Rule clause ─────────────────────────────────────────────────
    rid = winning_rule.get("id") or "unknown"
    rname = winning_rule.get("name") or "unknown"
    rver = winning_rule.get("version") or "unknown"
    lines.append(f"Rule applied: {rid} ({rname}) version {rver}")
    cond = (winning_rule.get("condition_dsl") or "").strip()
    if cond:
        lines.append(f"Condition: {cond}")
    prov = (winning_rule.get("threshold_provenance") or "").strip()
    if prov:
        lines.append(f"Threshold provenance: {prov}")
    lines.append("")

    # ── 3. Citation chain ──────────────────────────────────────────────
    if citations:
        lines.append("Regulatory authority:")
        seen: set[str] = set()
        # Deterministic order: by source then title.
        for c in sorted(citations, key=lambda x: ((x.get("source") or ""), (x.get("title") or ""))):
            src = (c.get("source") or "").strip()
            title = (c.get("title") or "").strip()
            key = f"{src}|{title}"
            if not src and not title:
                continue
            if key in seen:
                continue
            seen.add(key)
            if title and src:
                lines.append(f"  - {src}: {title}")
            else:
                lines.append(f"  - {src or title}")
        lines.append("")

    # ── 4. Jurisdiction ────────────────────────────────────────────────
    if jurisdictions:
        codes = sorted({(j.get("code") or "").strip() for j in jurisdictions if j.get("code")})
        if codes:
            lines.append(f"Jurisdiction: {', '.join(codes)}")
            lines.append("")

    # ── 5. Feature snapshot ────────────────────────────────────────────
    if feature_snapshot:
        lines.append("Feature snapshot at decision time:")
        for key in sorted(feature_snapshot.keys()):
            lines.append(f"  - {key}: {feature_snapshot[key]}")

    return "\n".join(lines).rstrip() + "\n"
