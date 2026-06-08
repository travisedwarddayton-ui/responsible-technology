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


# ── Localised label sets ───────────────────────────────────────────────────
# Reg 9316 §6.3(C) requires PR consumer disclosures to be bilingual. Only the
# fixed labels/phrases are translated here; variable content (rule id,
# condition_dsl, citation source/title, feature values) is technical and stays
# verbatim across languages. `en` strings reproduce the original output
# byte-for-byte — the differential test against the legacy explainer depends on
# it, so `lang="en"` (the default) is guaranteed unchanged.
_LABELS: dict[str, dict[str, Any]] = {
    "en": {
        "clean": (
            "No adverse action was taken on this event. The transaction "
            "was authorised under the credit facility's standing limits "
            "with no rule firings."
        ),
        "decision": {
            "freeze":         "Your credit facility was FROZEN.",
            "block_drawdown": "The requested transaction was DECLINED.",
            "decrease":       "Your credit limit was DECREASED.",
            "revoke":         "Your credit facility was REVOKED.",
            "require_review": "Your transaction was held for manual review.",
            "alert":          "An advisory flag was recorded on your account.",
        },
        "action_taken": "Action taken: {ct}.",
        "reason_code":  "Reason code: {rc}",
        "reason":       "Reason: {txt}",
        "rule_applied": "Rule applied: {rid} ({rname}) version {rver}",
        "condition":    "Condition: {cond}",
        "provenance":   "Threshold provenance: {prov}",
        "authority":    "Regulatory authority:",
        "jurisdiction": "Jurisdiction: {codes}",
        "snapshot":     "Feature snapshot at decision time:",
        "unknown":      "unknown",
    },
    "es": {
        "clean": (
            "No se tomó ninguna medida adversa en esta operación. La "
            "transacción fue autorizada conforme a los límites vigentes de la "
            "facilidad de crédito, sin que se activara ninguna regla."
        ),
        "decision": {
            "freeze":         "Su facilidad de crédito fue CONGELADA.",
            "block_drawdown": "La transacción solicitada fue RECHAZADA.",
            "decrease":       "Su límite de crédito fue REDUCIDO.",
            "revoke":         "Su facilidad de crédito fue REVOCADA.",
            "require_review": "Su transacción fue retenida para revisión manual.",
            "alert":          "Se registró una alerta informativa en su cuenta.",
        },
        "action_taken": "Medida tomada: {ct}.",
        "reason_code":  "Código de razón: {rc}",
        "reason":       "Razón: {txt}",
        "rule_applied": "Regla aplicada: {rid} ({rname}) versión {rver}",
        "condition":    "Condición: {cond}",
        "provenance":   "Procedencia del umbral: {prov}",
        "authority":    "Autoridad reguladora:",
        "jurisdiction": "Jurisdicción: {codes}",
        "snapshot":     "Valores de las características al momento de la decisión:",
        "unknown":      "desconocido",
    },
}


def render_notice(
    *,
    limit_event: dict[str, Any],
    winning_rule: dict[str, Any],
    reason_codes: list[dict[str, Any]],
    citations: list[dict[str, Any]],
    jurisdictions: list[dict[str, Any]],
    feature_snapshot: dict[str, Any],
    lang: str = "en",
) -> str:
    """Render the assembled Reg B notice text. Sections in fixed order:

      1. Decision line       — what was decided + reason code
      2. Rule clause         — rule id, name, condition (if disclosable)
      3. Citation chain      — every :Reference reached via CITES
      4. Jurisdictional context
      5. Feature snapshot    — the values that drove the decision

    `lang` selects the label set ("en" default, "es" for Puerto Rico /
    Reg 9316 §6.3(C)); an unknown code falls back to "en". If no rule fired
    (clean AUTHORISE), the renderer emits a much shorter "no adverse action
    taken" notice so the same endpoint can serve both decline and authorise
    events.
    """
    L = _LABELS.get(lang, _LABELS["en"])
    unknown = L["unknown"]
    change_type = (limit_event.get("change_type") or "").strip()
    reason_code = (limit_event.get("reason_code") or "").strip()

    # Clean-authorise short form.
    if not winning_rule.get("id") and change_type not in {"freeze", "decrease", "revoke", "require_review"}:
        return L["clean"]

    # ── 1. Decision line ────────────────────────────────────────────────
    decision_phrase = L["decision"].get(
        change_type, L["action_taken"].format(ct=change_type or unknown))

    lines: list[str] = [decision_phrase]
    if reason_code:
        lines.append(L["reason_code"].format(rc=reason_code))
    notice_text = _first_text(winning_rule, reason_codes)
    if notice_text:
        lines.append(L["reason"].format(txt=notice_text))
    lines.append("")

    # ── 2. Rule clause ─────────────────────────────────────────────────
    rid = winning_rule.get("id") or unknown
    rname = winning_rule.get("name") or unknown
    rver = winning_rule.get("version") or unknown
    lines.append(L["rule_applied"].format(rid=rid, rname=rname, rver=rver))
    cond = (winning_rule.get("condition_dsl") or "").strip()
    if cond:
        lines.append(L["condition"].format(cond=cond))
    prov = (winning_rule.get("threshold_provenance") or "").strip()
    if prov:
        lines.append(L["provenance"].format(prov=prov))
    lines.append("")

    # ── 3. Citation chain ──────────────────────────────────────────────
    if citations:
        lines.append(L["authority"])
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
            lines.append(L["jurisdiction"].format(codes=", ".join(codes)))
            lines.append("")

    # ── 5. Feature snapshot ────────────────────────────────────────────
    if feature_snapshot:
        lines.append(L["snapshot"])
        for key in sorted(feature_snapshot.keys()):
            lines.append(f"  - {key}: {feature_snapshot[key]}")

    return "\n".join(lines).rstrip() + "\n"
