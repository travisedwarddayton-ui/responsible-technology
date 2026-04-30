"""DSL parser + evaluator unit tests.

Validates every condition_dsl in the v1 rule library compiles without error.
"""
from __future__ import annotations

import pathlib
import yaml
import pytest
from vm.rules.dsl import compile_expr, eval_expr, DSLError

ONTOLOGY_RULES = pathlib.Path(__file__).parent.parent / "ontology" / "rules"


def _load_all_rules() -> list[dict]:
    """Load every rule yaml under ontology/rules/, including core/, states/, federal/."""
    out = []
    paths = (
        list(ONTOLOGY_RULES.glob("_v1_*.yaml"))
        + list(ONTOLOGY_RULES.glob("core/*.yaml"))
        + list(ONTOLOGY_RULES.glob("states/*.yaml"))
        + list(ONTOLOGY_RULES.glob("federal/*.yaml"))
    )
    for f in paths:
        doc = yaml.safe_load(f.read_text())
        if not isinstance(doc, dict):
            continue
        defaults = doc.get("defaults", {}) or {}
        for r in doc.get("rules", []) or []:
            merged = {**defaults, **r}
            merged["_source_file"] = str(f.relative_to(ONTOLOGY_RULES))
            out.append(merged)
    return out


# ── Compile every v1 rule ────────────────────────────────────────────────

def test_every_v1_rule_compiles():
    rules = _load_all_rules()
    assert len(rules) >= 1500, f"expected ≥1500 rules, got {len(rules)}"
    failures = []
    for r in rules:
        try:
            compile_expr(r["condition_dsl"].strip())
        except DSLError as e:
            failures.append((r["id"], r["_source_file"], str(e), r["condition_dsl"]))
    assert not failures, "DSL compile failures:\n" + "\n".join(
        f"  {rid} ({src}): {err}\n    DSL: {dsl}" for rid, src, err, dsl in failures
    )


# ── Eval primitives ─────────────────────────────────────────────────────

def test_literal_compares():
    ast = compile_expr("feature.x > 5")
    assert eval_expr(ast, {"feature": {"x": 10}}) is True
    assert eval_expr(ast, {"feature": {"x": 3}}) is False
    assert eval_expr(ast, {"feature": {"x": None}}) is False  # null guard

def test_and_or_short_circuit():
    ast = compile_expr("feature.a > 0 && feature.b > 0")
    assert eval_expr(ast, {"feature": {"a": 1, "b": 1}}) is True
    assert eval_expr(ast, {"feature": {"a": 0, "b": 1}}) is False
    # b not evaluated when a=0
    assert eval_expr(ast, {"feature": {"a": 0}}) is False

def test_in_membership():
    ast = compile_expr("person.kyc_status in ['rejected','expired']")
    assert eval_expr(ast, {"person": {"kyc_status": "expired"}}) is True
    assert eval_expr(ast, {"person": {"kyc_status": "verified"}}) is False

def test_negation():
    ast = compile_expr("!person.pep_flag")
    assert eval_expr(ast, {"person": {"pep_flag": False}}) is True
    assert eval_expr(ast, {"person": {"pep_flag": True}}) is False

def test_arithmetic_in_threshold():
    ast = compile_expr("feature.drawdown_sum_24h > facility.current_limit * 0.5")
    ctx = {"feature": {"drawdown_sum_24h": 600}, "facility": {"current_limit": 1000}}
    assert eval_expr(ast, ctx) is True
    ctx = {"feature": {"drawdown_sum_24h": 400}, "facility": {"current_limit": 1000}}
    assert eval_expr(ast, ctx) is False

def test_duration_now():
    ast = compile_expr("person.kyc_expires_at < now() + duration('14d')")
    import datetime as dt
    soon = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)
    assert eval_expr(ast, {"person": {"kyc_expires_at": soon}}) is True
    far = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)
    assert eval_expr(ast, {"person": {"kyc_expires_at": far}}) is False

def test_disallowed_root():
    with pytest.raises(DSLError):
        compile_expr("os.system > 1")

def test_disallowed_func():
    with pytest.raises(DSLError):
        compile_expr("eval('x') == 1")

def test_unknown_path_returns_none_not_error():
    ast = compile_expr("feature.never_seen > 5")
    assert eval_expr(ast, {"feature": {}}) is False
