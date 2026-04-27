"""CI gates — runs every yaml/dsl/spec check the architecture demands.

Exits non-zero on the first failure. Each check is independent and prints
its own summary so you can see what passed before the break.

Checks:
  1. Every rule YAML parses + has required fields
  2. Every condition_dsl compiles
  3. Every reads:feature.X has a corresponding entry in FEATURE_CATALOG
  4. Every carries:CODE has a matching :ReasonCode YAML entry
  5. Every cites:source has a matching :Reference YAML entry
  6. Every reason code has a notice-grade description (≥30 chars, ends in '.')
"""

from __future__ import annotations

import pathlib
import sys
import yaml

ROOT = pathlib.Path(__file__).parent.parent
ONTOLOGY = ROOT / "ontology"

# Allow `import vm.*` when run from CI without install
sys.path.insert(0, str(ROOT / "src"))

from vm.rules.dsl import compile_expr, DSLError  # noqa: E402
from vm.features.catalog import all_feature_names  # noqa: E402

GREEN = "\033[32m"; RED = "\033[31m"; YEL = "\033[33m"; END = "\033[0m"


def _load_bundled(yaml_path: pathlib.Path, key: str) -> list[dict]:
    doc = yaml.safe_load(yaml_path.read_text()) or {}
    defaults = doc.get("defaults", {}) or {}
    return [{**defaults, **e} for e in doc.get(key, [])]


def _all_rules() -> list[dict]:
    out = []
    for f in (ONTOLOGY / "rules").glob("_v1_*.yaml"):
        for r in _load_bundled(f, "rules"):
            r["_source_file"] = str(f.relative_to(ROOT))
            out.append(r)
    return out


def _all_reason_codes() -> list[dict]:
    out = []
    for f in (ONTOLOGY / "reason-codes").glob("*.yaml"):
        out.extend(_load_bundled(f, "reason_codes"))
    return out


def _all_references() -> list[dict]:
    out = []
    for f in (ONTOLOGY / "references").glob("*.yaml"):
        out.extend(_load_bundled(f, "references"))
    return out


def fail(msg: str) -> None:
    print(f"{RED}✗ {msg}{END}")
    sys.exit(1)


def ok(msg: str) -> None:
    print(f"{GREEN}✓ {msg}{END}")


def warn(msg: str) -> None:
    print(f"{YEL}· {msg}{END}")


def check_rules_parse() -> list[dict]:
    rules = _all_rules()
    if len(rules) < 30:
        fail(f"expected ≥30 rules, got {len(rules)}")
    required = {"id", "name", "tier", "effect", "priority",
                "condition_dsl", "threshold_provenance", "description"}
    for r in rules:
        missing = required - set(r)
        if missing:
            fail(f"{r.get('id','?')} ({r.get('_source_file')}): missing {missing}")
    ok(f"{len(rules)} rules parsed; all required fields present")
    return rules


def check_dsl_compiles(rules: list[dict]) -> None:
    bad: list[tuple[str, str]] = []
    for r in rules:
        try:
            compile_expr(r["condition_dsl"].strip())
        except DSLError as e:
            bad.append((r["id"], str(e)))
    if bad:
        for rid, err in bad:
            warn(f"{rid}: {err}")
        fail(f"{len(bad)}/{len(rules)} condition_dsl failed to compile")
    ok(f"{len(rules)} condition_dsl compiled clean")


def check_features_resolve(rules: list[dict]) -> None:
    catalog = all_feature_names()
    missing: dict[str, list[str]] = {}
    for r in rules:
        for read in (r.get("reads") or []):
            if not isinstance(read, str): continue
            if read.startswith("feature."):
                name = read.split(".", 1)[1]
                if name not in catalog:
                    missing.setdefault(name, []).append(r["id"])
    if missing:
        for f, refs in missing.items():
            warn(f"feature.{f} referenced by {refs} but missing from FEATURE_CATALOG")
        fail(f"{len(missing)} features referenced but not defined")
    ok(f"all feature.X references resolve to FEATURE_CATALOG entries")


def check_reason_codes(rules: list[dict]) -> None:
    codes = {rc["code"] for rc in _all_reason_codes()}
    missing: dict[str, list[str]] = {}
    for r in rules:
        for c in (r.get("carries") or []):
            if c not in codes:
                missing.setdefault(c, []).append(r["id"])
    if missing:
        for c, refs in missing.items():
            warn(f"ReasonCode {c!r} referenced by {refs} but missing from reason-codes/")
        fail(f"{len(missing)} reason codes carried but undefined")
    ok(f"{len(codes)} reason codes; every CARRIES resolves")

    # Notice-grade descriptions
    bad = []
    for rc in _all_reason_codes():
        d = (rc.get("description") or "").strip()
        if len(d) < 30 or not d.endswith("."):
            bad.append(rc["code"])
    if bad:
        for c in bad:
            warn(f"{c}: description too short or missing terminal period")
        fail(f"{len(bad)} reason codes have non-notice-grade descriptions")
    ok("every reason code description is notice-grade (≥30 chars, ends '.')")


def check_references(rules: list[dict]) -> None:
    refs = {r["source"] for r in _all_references()}
    missing: dict[str, list[str]] = {}
    for r in rules:
        for c in (r.get("cites") or []):
            if c not in refs:
                missing.setdefault(c, []).append(r["id"])
        # threshold_provenance must also resolve
        prov = r.get("threshold_provenance")
        if prov and prov not in refs and prov not in {"operator_policy"}:
            missing.setdefault(prov, []).append(r["id"])
    if missing:
        for c, refs_using in missing.items():
            warn(f"Reference {c!r} cited by {refs_using} but missing from references/")
        fail(f"{len(missing)} references cited but undefined")
    ok(f"{len(refs)} references; every CITES + threshold_provenance resolves")


def main() -> int:
    print(f"\n{GREEN}=== Virtual Marker · CI gates ==={END}\n")
    rules = check_rules_parse()
    check_dsl_compiles(rules)
    check_features_resolve(rules)
    check_reason_codes(rules)
    check_references(rules)
    print(f"\n{GREEN}all checks passed{END}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
