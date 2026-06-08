"""The PR-readiness deliverable manifest — the single declarative surface.

This list *is* the engineering plan. The Phase-1 plan graph builds one node
per deliverable (topologically, on `blocked_by`); the Phase-2 gap graph runs
every `check`; Phase-3 "altering the graph" means editing this file.

Each deliverable is pure data + two callables over a read-only `Ctx`:

    check(ctx) -> (satisfied: bool, evidence: str)   # measured vs the LIVE system
    apply(ctx) -> (status: str, evidence: str)        # idempotent engineering action

`check` never mutates. `apply` is safe to re-run: it short-circuits when
`check` already passes, only writes *new* files, and for anything that would
edit a critical file, mutate the live FalkorDB, or needs an external feed /
legal sign-off, it records the blocker instead of guessing — so the gap stays
honest rather than being papered over.

`kind` drives severity weighting and tells Phase 3 who can close the gap:
    code            — I can write it now (new file)
    seed            — needs the seeder run against the live engine
    edit            — needs an edit to an existing critical file (proposed)
    data_integration— needs an external feed/provider (out of my hands)
    localization    — needs translated copy
    legal           — needs counsel sign-off (gates everything)
    promotion       — shadow→active after backtest
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


# ── Read-only context loaded once per graph run ────────────────────────────

@dataclass
class Ctx:
    root: Path
    rules_engine: dict[str, Any]      # parsed rules-engine.json (a SNAPSHOT, may be stale)
    catalog_src: str                  # features/catalog.py source
    notice_src: str                   # decisions/notice.py source
    pr_rules: dict[str, Any]          # parsed ontology/rules/states/us-pr.yaml
    nj_src_hardcodes: int             # count of "US-NJ" literals under src/
    # ── live FalkorDB probe (the SOURCE OF TRUTH; None when unreachable) ──
    # Phase-3 correction: an early run measured D2/D3 against the stale JSON
    # snapshot and reported "PR not seeded" — but the live graph already had
    # the 24 R-PR rules + US-PR jurisdiction. Measure truth, fall back to the
    # snapshot only when FalkorDB is out of reach (e.g. host-side dev).
    live_rule_ids: list[str] | None = None
    live_jurisdictions: list[str] | None = None
    live_pr_active: int = 0

    @classmethod
    def load(cls, root: str | Path) -> "Ctx":
        root = Path(root)

        def _read(p: str) -> str:
            fp = root / p
            return fp.read_text(encoding="utf-8") if fp.exists() else ""

        def _json(p: str) -> dict:
            try:
                return json.loads(_read(p) or "{}")
            except Exception:
                return {}

        pr_rules: dict[str, Any] = {}
        pr_path = root / "ontology/rules/states/us-pr.yaml"
        if pr_path.exists():
            try:
                import yaml  # PyYAML is a project dep
                pr_rules = yaml.safe_load(pr_path.read_text(encoding="utf-8")) or {}
            except Exception:
                pr_rules = {}

        nj = 0
        src = root / "src"
        if src.exists():
            for f in src.rglob("*.py"):
                # Don't count this loop's own definitional references to the
                # string "US-NJ" (the deliverable text, the counter itself) —
                # an early run inflated the tally by measuring the measurer.
                if "workflows/pr_readiness" in f.as_posix():
                    continue
                try:
                    nj += f.read_text(encoding="utf-8").count("US-NJ")
                except Exception:
                    pass

        # Probe the live graph (source of truth). Graceful: any failure → None,
        # and the checks transparently fall back to the JSON snapshot.
        live_ids = live_juris = None
        live_pr_active = 0
        try:
            import os
            from falkordb import FalkorDB
            g = FalkorDB(
                host=os.getenv("VM_FALKOR_HOST", "localhost"),
                port=int(os.getenv("VM_FALKOR_PORT", "6379")),
            ).select_graph(os.getenv("VM_FALKOR_GRAPH", "vm"))
            rows = g.query("MATCH (r:Rule) RETURN r.id, r.status").result_set
            live_ids = [row[0] for row in rows]
            live_pr_active = sum(
                1 for rid, st in rows
                if str(rid).startswith("R-PR-") and st == "active"
            )
            live_juris = [row[0] for row in
                          g.query("MATCH (j:Jurisdiction) RETURN j.code").result_set]
        except Exception:
            pass

        return cls(
            root=root,
            rules_engine=_json("rules-engine.json"),
            catalog_src=_read("src/vm/features/catalog.py"),
            notice_src=_read("src/vm/decisions/notice.py"),
            pr_rules=pr_rules,
            nj_src_hardcodes=nj,
            live_rule_ids=live_ids,
            live_jurisdictions=live_juris,
            live_pr_active=live_pr_active,
        )

    # ── truth-preferring accessors (live FalkorDB → snapshot fallback) ──────
    def all_rule_ids(self) -> list[str]:
        return self.live_rule_ids if self.live_rule_ids is not None else self.engine_rule_ids()

    def all_jurisdictions(self) -> list[str]:
        if self.live_jurisdictions is not None:
            return self.live_jurisdictions
        return list(self.rules_engine.get("jurisdictions") or [])

    def source_label(self) -> str:
        return "live FalkorDB" if self.live_rule_ids is not None else "rules-engine.json snapshot"

    # convenience derived views ------------------------------------------------
    def pr_rule_ids(self) -> list[str]:
        return [r.get("id", "") for r in (self.pr_rules.get("rules") or [])]

    def pr_feature_names(self) -> list[str]:
        names: set[str] = set()
        for r in (self.pr_rules.get("rules") or []):
            for path in (r.get("reads") or []):
                if isinstance(path, str) and path.startswith("feature."):
                    names.add(path.split(".", 1)[1])
        return sorted(names)

    def pr_cited_refs(self) -> list[str]:
        refs: set[str] = set()
        for r in (self.pr_rules.get("rules") or []):
            for c in (r.get("cites") or []):
                refs.add(c)
        return sorted(refs)

    def engine_rule_ids(self) -> list[str]:
        rules = self.rules_engine.get("rules") or []
        return [r.get("id", "") for r in rules if isinstance(r, dict)]


@dataclass
class Deliverable:
    id: str
    title: str
    kind: str
    weight: int                          # severity weight for fidelity scoring
    check: Callable[[Ctx], tuple[bool, str]]
    apply: Callable[[Ctx], tuple[str, str]]
    blocked_by: tuple[str, ...] = ()
    fill_hint: str = ""


# ── apply() helpers (idempotent, new-files-only) ───────────────────────────

def _noop_apply(status: str, hint: str) -> Callable[[Ctx], tuple[str, str]]:
    """For deliverables I can't safely auto-close (external/legal/edit/seed):
    record the blocker + the exact next action. Honest, not papered over."""
    return lambda ctx: (status, hint)


def _apply_references_bundle(ctx: Ctx) -> tuple[str, str]:
    """REAL idempotent action: generate ontology/references/states/us-pr.yaml
    as :Reference stubs for every id the PR rules `cites:` — closing the
    dangling-CITES gap. New file only; re-run rewrites deterministically."""
    out = ctx.root / "ontology/references/states/us-pr.yaml"
    cited = ctx.pr_cited_refs()
    if not cited:
        return ("blocked_on_deps", "us-pr.yaml not loaded; nothing to cite")
    lines = [
        "# AUTO-GENERATED by vm.workflows.pr_readiness (Phase 1).",
        "# :Reference stubs for every authority the US-PR rule bundle cites.",
        "# Titles/URLs are placeholders — a human fills authoritative metadata,",
        "# but the nodes now exist so CITES edges resolve instead of dangling.",
        "references:",
    ]
    for rid in cited:
        lines.append(f"  - id: {rid}")
        lines.append(f"    source: {rid}")
        lines.append(f'    title: "TODO — authoritative title for {rid}"')
        lines.append('    url: ""')
        lines.append("    published_at: null")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ("completed", f"wrote {out.relative_to(ctx.root)} with {len(cited)} :Reference stubs")


_LEGACY_SEEDER = "ontology/_seed_v1_rules_engine.py"
_DEPRECATION_BANNER = (
    "# DEPRECATED (vm.workflows.pr_readiness D4): NJ-only seeder retained for\n"
    "# historical reference. The canonical seeder is scripts/seed_ontology.py,\n"
    "# which globs ontology/rules/states/*.yaml (all jurisdictions incl. US-PR)\n"
    "# and is what scripts/bootstrap.py runs. Do not extend this file.\n"
)


def _apply_deprecate_legacy_seeder(ctx: Ctx) -> tuple[str, str]:
    """REAL idempotent action: mark the legacy NJ-only seeder DEPRECATED so the
    two seeders no longer silently diverge. Comment-only — does not touch the
    canonical seeder's behaviour."""
    fp = ctx.root / _LEGACY_SEEDER
    if not fp.exists():
        return ("already_satisfied", f"{_LEGACY_SEEDER} absent — nothing to deprecate")
    txt = fp.read_text(encoding="utf-8")
    if "DEPRECATED (vm.workflows.pr_readiness D4)" in txt:
        return ("already_satisfied", "legacy seeder already marked DEPRECATED")
    fp.write_text(_DEPRECATION_BANNER + txt, encoding="utf-8")
    return ("completed", f"prepended DEPRECATED banner to {_LEGACY_SEEDER}")


def _apply_feature_scaffold(ctx: Ctx) -> tuple[str, str]:
    """REAL idempotent action: scaffold the PR features the bundle reads into a
    NEW file (ontology/features/pr_features.yaml) — does not edit catalog.py.
    Each entry is a stub the data team fills with SQL or marks external-feed."""
    out = ctx.root / "ontology/features/pr_features.yaml"
    feats = ctx.pr_feature_names()
    if not feats:
        return ("blocked_on_deps", "us-pr.yaml not loaded; no features to scaffold")
    lines = [
        "# AUTO-GENERATED by vm.workflows.pr_readiness (Phase 1).",
        "# The features the US-PR rule bundle READS. None exist in",
        "# features/catalog.py yet — until they do, every PR Tier-1 block rule",
        "# fail-closes to NOT-firing (no protection). Fill `sql` for the ones",
        "# computable from local tables; mark `source: external_feed` otherwise.",
        "features:",
    ]
    for f in feats:
        external = any(k in f for k in ("exclusion_list", "outside_territory",
                                        "operator_affiliated", "extended_credit"))
        lines.append(f"  - name: {f}")
        lines.append(f"    source: {'external_feed' if external else 'postgres'}")
        lines.append("    sql: \"\"        # TODO")
        lines.append("    refresh_on: []  # TODO NOTIFY channels")
        lines.append("    ttl_s: 0")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ("completed", f"wrote {out.relative_to(ctx.root)} with {len(feats)} feature stubs")


# ── Generic check() builders ───────────────────────────────────────────────

def _check_file(rel: str, must_contain: list[str] | None = None):
    def _c(ctx: Ctx) -> tuple[bool, str]:
        fp = ctx.root / rel
        if not fp.exists():
            return (False, f"{rel} missing")
        if must_contain:
            txt = fp.read_text(encoding="utf-8")
            missing = [m for m in must_contain if m not in txt]
            if missing:
                return (False, f"{rel} present but missing {missing}")
        return (True, f"{rel} present")
    return _c


# ── THE MANIFEST (Phase 3 edits THIS) ──────────────────────────────────────

DELIVERABLES: list[Deliverable] = [

    Deliverable(
        id="D1_references_bundle", kind="code", weight=3,
        title="US-PR :Reference bundle so PR rule CITES edges resolve",
        check=lambda c: (
            (c.root / "ontology/references/states/us-pr.yaml").exists()
            and bool(c.pr_cited_refs()),
            "references/states/us-pr.yaml exists"
            if (c.root / "ontology/references/states/us-pr.yaml").exists()
            else "MISSING references/states/us-pr.yaml (PR rules cite "
                 f"{len(c.pr_cited_refs())} undefined authorities)",
        ),
        apply=_apply_references_bundle,
        fill_hint="Generate :Reference stubs from PR rule cites; human fills metadata.",
    ),

    Deliverable(
        id="D2_jurisdiction_seeded", kind="seed", weight=4,
        title="US-PR :Jurisdiction present in the live engine",
        check=lambda c: (
            "US-PR" in c.all_jurisdictions(),
            f"US-PR :Jurisdiction present ({c.source_label()})"
            if "US-PR" in c.all_jurisdictions()
            else f"US-PR jurisdiction absent ({c.source_label()})",
        ),
        apply=_noop_apply(
            "blocked_on_deps",
            "Run the reconciled seeder (D4) to MERGE US-PR :Jurisdiction into FalkorDB, "
            "then re-export rules-engine.json.",
        ),
        blocked_by=("D4_seeder_reconciled",),
        fill_hint="Seed US-PR jurisdiction node + re-export.",
    ),

    Deliverable(
        id="D3_rules_seeded", kind="seed", weight=5,
        title="The 24 R-PR-* rules loaded into the live engine",
        check=lambda c: (
            any(rid.startswith("R-PR-") for rid in c.all_rule_ids()),
            f"{sum(str(r).startswith('R-PR-') for r in c.all_rule_ids())} R-PR rules live "
            f"({c.source_label()})"
            if any(str(r).startswith("R-PR-") for r in c.all_rule_ids())
            else f"0/{len(c.pr_rule_ids())} R-PR rules in engine ({c.source_label()})",
        ),
        apply=_noop_apply(
            "blocked_on_deps",
            "Run reconciled seeder over ontology/rules/states/us-pr.yaml; verify "
            "§12.8 queries return zero rows; re-export rules-engine.json.",
        ),
        blocked_by=("D1_references_bundle", "D2_jurisdiction_seeded", "D4_seeder_reconciled"),
        fill_hint="Seed the PR bundle; gate on reason-code + citation verification.",
    ),

    Deliverable(
        id="D4_seeder_reconciled", kind="code", weight=3,
        title="One canonical seeder loads rules/states/*.yaml; legacy marked deprecated",
        check=lambda c: (
            "rules/states" in (c.root / "scripts/seed_ontology.py").read_text("utf-8")
            and (not (c.root / _LEGACY_SEEDER).exists()
                 or "DEPRECATED (vm.workflows.pr_readiness D4)"
                 in (c.root / _LEGACY_SEEDER).read_text("utf-8")),
            "seed_ontology.py is canonical (globs rules/states); legacy seeder deprecated"
            if "rules/states" in (c.root / "scripts/seed_ontology.py").read_text("utf-8")
            and (not (c.root / _LEGACY_SEEDER).exists()
                 or "DEPRECATED (vm.workflows.pr_readiness D4)"
                 in (c.root / _LEGACY_SEEDER).read_text("utf-8"))
            else "legacy _seed_v1_rules_engine.py still diverges (not marked deprecated)",
        ),
        apply=_apply_deprecate_legacy_seeder,
        fill_hint="seed_ontology.py is canonical; deprecate the NJ-only legacy seeder.",
    ),

    Deliverable(
        id="D5_features_defined", kind="code", weight=5,
        title="The 23 PR features the bundle READS exist in the catalog",
        check=lambda c: (
            all(f in c.catalog_src for f in c.pr_feature_names()) and bool(c.pr_feature_names()),
            "all PR features in catalog"
            if c.pr_feature_names() and all(f in c.catalog_src for f in c.pr_feature_names())
            else (f"{sum(f in c.catalog_src for f in c.pr_feature_names())}/"
                  f"{len(c.pr_feature_names())} PR features defined in catalog.py "
                  "(unbacked Tier-1 blocks fail-close to silent no-fire)"),
        ),
        apply=_apply_feature_scaffold,
        fill_hint="Scaffold the read features; fill SQL or mark external_feed.",
    ),

    Deliverable(
        id="D6_exclusion_list_feed", kind="data_integration", weight=4,
        title="PRGC Voluntary + Involuntary exclusion-list feed (72h sync; OFAC cross-link)",
        check=lambda c: (
            (c.root / "src/vm/integrations/prgc_exclusion.py").exists(),
            "PRGC exclusion integration present"
            if (c.root / "src/vm/integrations/prgc_exclusion.py").exists()
            else "no PRGC exclusion-list integration (R-PR-002/003 unbacked)",
        ),
        apply=_noop_apply(
            "blocked_external",
            "External feed: obtain PRGC list access; build a 72h-cadence ingester that "
            "populates is_pr_on_voluntary/involuntary_exclusion_list. Requires PRGC creds.",
        ),
        blocked_by=("D5_features_defined",),
        fill_hint="External: PRGC list access + ingester.",
    ),

    Deliverable(
        id="D7_geolocation_border", kind="data_integration", weight=3,
        title="Geolocation / border-control feed (Act 2.3(7) off-shore block)",
        check=lambda c: (
            (c.root / "src/vm/integrations/geolocation.py").exists(),
            "geolocation integration present"
            if (c.root / "src/vm/integrations/geolocation.py").exists()
            else "no geolocation provider (R-PR-009 is_pr_outside_territory unbacked)",
        ),
        apply=_noop_apply(
            "blocked_external",
            "External: integrate a gaming-grade gelocation provider (e.g. GeoComply) to "
            "compute is_pr_outside_territory on the auth path.",
        ),
        blocked_by=("D5_features_defined",),
        fill_hint="External: geolocation provider.",
    ),

    Deliverable(
        id="D8_financial_capacity", kind="data_integration", weight=4,
        title="Financial-capacity model (Act 2.3(12) patent-cited mandate)",
        check=lambda c: (
            "pr_risk_pattern_score" in c.catalog_src and "STUB(D8)" not in c.catalog_src,
            "financial-capacity model backs the PR capacity features"
            if ("pr_risk_pattern_score" in c.catalog_src and "STUB(D8)" not in c.catalog_src)
            else "PR capacity features are STUBs (return 0/false) — needs the income→ceiling "
                 "scoring model (R-PR-018/019, the patent-foundation rules)",
        ),
        apply=_noop_apply(
            "blocked_external",
            "Income-derived ceiling model: needs declared-income / affordability inputs + a "
            "scoring fn feeding pr_risk_pattern_score & pr_wager_exceeds_financial_capacity.",
        ),
        blocked_by=("D5_features_defined",),
        fill_hint="Model: income→capacity ceiling.",
    ),

    Deliverable(
        id="D9_spanish_localization", kind="localization", weight=2,
        title="Bilingual ECOA/RG notices (Reg 9316 §6.3(C) mandates Spanish)",
        check=lambda c: (
            "lang" in c.notice_src or "es" in c.notice_src.lower().split() or
            "spanish" in c.notice_src.lower(),
            "notice.py has localization hook"
            if ("lang" in c.notice_src or "spanish" in c.notice_src.lower())
            else "notice.py is English-only; PR requires bilingual disclosures",
        ),
        apply=_noop_apply(
            "proposed",
            "Edit notice.py to take a `lang` param and render ES/EN; PR consumer "
            "disclosures (ASSMCA PAS line etc.) must be bilingual. (Critical-file edit.)",
        ),
        fill_hint="Add lang param + ES copy to notice renderer.",
    ),

    Deliverable(
        id="D10_credit_prohibition_resolved", kind="legal", weight=6,
        title="Reg 9316 §6.3(D) credit-prohibition cleared for the VM issuer model",
        check=lambda c: (
            (c.root / "docs/remediation/specs/PR-credit-6.3D-resolution.md").exists(),
            "§6.3(D) resolution memo present"
            if (c.root / "docs/remediation/specs/PR-credit-6.3D-resolution.md").exists()
            else "UNRESOLVED: §6.3(D) bars operator/affiliate credit; VM is a credit "
                 "facility. Needs counsel ruling that Cross River = independent issuer.",
        ),
        apply=_noop_apply(
            "blocked_legal",
            "Counsel must rule whether the Cross River/VM issuer sits outside "
            "'operator affiliate/agent' under §6.3(D), then encode the distinction in "
            "is_pr_funding_from_extended_credit (block operator credit, permit indep issuer). "
            "GATES the whole PR launch.",
        ),
        fill_hint="LEGAL — gates everything. Capture ruling as a spec memo.",
    ),

    Deliverable(
        id="D11_dehardcode_jurisdiction", kind="edit", weight=2,
        title="Remove hardcoded US-NJ runtime defaults; flow jurisdiction from person/binding",
        check=lambda c: (
            c.nj_src_hardcodes <= 4,
            f"{c.nj_src_hardcodes} 'US-NJ' literals under src/ "
            + ("(acceptable)" if c.nj_src_hardcodes <= 4
               else "— simulate/chat/i2c default to NJ; PR traffic must not inherit it"),
        ),
        apply=_noop_apply(
            "proposed",
            "Replace US-NJ literal defaults with person.jurisdiction_code resolution in "
            "chat/tools.py, service/api.py, decisions router, i2c router.",
        ),
        fill_hint="De-hardcode US-NJ across the runtime surface.",
    ),

    Deliverable(
        id="D12_rules_promoted", kind="promotion", weight=3,
        title="PR rules backtested + promoted shadow→active",
        check=lambda c: (
            c.live_pr_active > 0,
            f"{c.live_pr_active} R-PR rules active ({c.source_label()})"
            if c.live_pr_active > 0
            else "all PR rules shadow (shadow_until 2026-12-31); none enforce yet",
        ),
        apply=_noop_apply(
            "blocked_on_deps",
            "Backtest each PR rule against history, attach report to YAML PR, flip "
            "shadow→active. Requires D3 + D5 + D10 first.",
        ),
        blocked_by=("D3_rules_seeded", "D5_features_defined", "D10_credit_prohibition_resolved"),
        fill_hint="Backtest + promote after seeding, features, and legal clearance.",
    ),
]


def deliverables_in_order() -> list[Deliverable]:
    """Topological sort on blocked_by (Kahn's) — deterministic tiebreak on id.
    Mirrors workflows.remediation.prioritizer so the plan graph is stable."""
    by_id = {d.id: d for d in DELIVERABLES}
    indeg = {d.id: len([b for b in d.blocked_by if b in by_id]) for d in DELIVERABLES}
    out: list[Deliverable] = []
    ready = sorted([i for i, n in indeg.items() if n == 0])
    while ready:
        cur = ready.pop(0)
        out.append(by_id[cur])
        for d in DELIVERABLES:
            if cur in d.blocked_by and indeg[d.id] > 0:
                indeg[d.id] -= 1
                if indeg[d.id] == 0:
                    ready.append(d.id)
        ready.sort()
    # any cycle remnants appended deterministically
    for d in DELIVERABLES:
        if d not in out:
            out.append(d)
    return out
