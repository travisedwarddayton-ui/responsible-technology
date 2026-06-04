---
spec_id: P0-5
gap_section: "M-3: rt_capital.exclusivity feature flag (PM4)"
priority: P0
item_type: code_proposal   # split: schema_migration (seed) + mechanical_edit (wire-in)
affected_files:
  - scripts/migrations/   # new seed migration
  - src/vm/workflows/phase_a/nodes/a4_*.py   # exact file TBD by read
  - scripts/bootstrap.py   # if it does feature_flags seed
affected_tests:
  - tests/test_exclusivity_flag.py   # NEW
  - tests/test_phase_a_*.py   # existing — must remain green
blocked_by: []
---

# P0-5 — Seed and wire `rt_capital.exclusivity` feature flag

## Problem

Spec §5.4 PM4 describes a whitelist mode: when `rt_capital.exclusivity = single_operator`, new bindings are restricted to a single named operator. The flag is **referenced in `_v1_spec_requirements.yaml:510` and l.911** as the gating mechanism for "choosing which operators we onboard," but:

- No row exists in `ref.feature_flags` for `rt_capital.exclusivity`.
- No code reads the flag at binding-mint time (`phase_a.a4_*`).
- The behaviour is therefore: any onboarded operator can bind any verified person.

## Change-list (file:line)

### Edit 1 — new migration `scripts/migrations/007_seed_exclusivity_flag.sql`

```sql
-- Seed the rt_capital.exclusivity feature flag.
-- Default: multi-operator (no restriction). Operators can flip to
-- single_operator with a target_operator_id for whitelist mode.

INSERT INTO ref.feature_flags (flag_key, flag_value, description, updated_at)
VALUES (
  'rt_capital.exclusivity',
  '{"mode": "multi_operator", "target_operator_id": null}'::jsonb,
  'Binding-mint exclusivity: multi_operator (no restriction) | single_operator (only target_operator_id allowed). Spec §5.4 PM4.',
  now()
)
ON CONFLICT (flag_key) DO NOTHING;
```

### Edit 2 — read the flag in `phase_a` binding-mint node

The exact file is one of `src/vm/workflows/phase_a/nodes/a4_*.py`. The remediation graph's `load_target_context` will identify it (likely `a4_mint_binding.py` or `a4_validate_jurisdiction.py`). The shape of the edit:

```python
# Before mint, fetch the exclusivity flag
with cursor() as cur:
    cur.execute(
        "SELECT flag_value FROM ref.feature_flags "
        "WHERE flag_key = 'rt_capital.exclusivity'"
    )
    row = cur.fetchone()
flag = (row["flag_value"] if row else {}) or {}
mode = flag.get("mode", "multi_operator")
target = flag.get("target_operator_id")

if mode == "single_operator":
    if target is None:
        # Misconfigured: single_operator mode requires a target
        state["error"] = "exclusivity_misconfigured"
        return state
    if str(state["operator_id"]) != str(target):
        state["error"] = "exclusivity_violation"
        state["reason_code"] = "OPERATOR_NOT_WHITELISTED"
        return state

# ... proceed with binding mint
```

The exact placement is "after operator and person are resolved, before INSERT INTO platform.binding." If the node already does an operator-validity check (it likely does — `a4_validate_jurisdiction` is named that way), insert the exclusivity check immediately AFTER jurisdiction validation succeeds.

### Edit 3 — `ontology/spec-requirements/_v1_spec_requirements.yaml:484-510` (T_REF_FEATURE_FLAGS table)

Add an `implementation_examples:` block listing seeded flags so the spec inventory is self-documenting:

```diff
   - id: T_REF_FEATURE_FLAGS
     ...
     summary: Feature flags for gradual rollout (e.g. rt_capital.exclusivity = single_operator).
+    seeded_flags:
+      - rt_capital.exclusivity   # PM4 binding whitelist mode
```

## Acceptance criteria

1. After `make reset`, `SELECT flag_value FROM ref.feature_flags WHERE flag_key = 'rt_capital.exclusivity'` returns `{"mode": "multi_operator", "target_operator_id": null}`.
2. With flag at default (`multi_operator`), `phase_a` mints bindings for any onboarded operator — existing behaviour preserved.
3. With flag set to `{"mode": "single_operator", "target_operator_id": "<uuid-A>"}`, `phase_a` minting a binding to operator A succeeds.
4. Same configuration, `phase_a` minting a binding to operator B (≠ A) **fails** with `state.error == "exclusivity_violation"`, `state.reason_code == "OPERATOR_NOT_WHITELISTED"`, and **no row is written to `platform.binding`**.
5. Misconfigured (`single_operator` with `target_operator_id == null`) produces a clear error and refuses to mint.
6. Flipping the flag at runtime (UPDATE on `ref.feature_flags`) affects subsequent binding mints without service restart (the read is per-invocation).

## Invariants

- I1. Existing `phase_a` tests stay green. The default flag value preserves multi-operator behaviour, so any test that doesn't set the flag sees the legacy path.
- I2. The phase_a topology (node graph) is unchanged. Only the body of one node is modified.
- I3. Idempotency: `INSERT ... ON CONFLICT DO NOTHING` makes the seed safe to re-run.

## New tests

`tests/test_exclusivity_flag.py`:

```python
def test_default_multi_operator_allows_all():
    # Flag at default; mint binding to any operator; assert success.

def test_single_operator_allows_target():
    # SET flag to single_operator with target=A; mint to A; success.

def test_single_operator_blocks_non_target():
    # SET flag to single_operator with target=A; mint to B; assert
    # state.error="exclusivity_violation", reason_code=OPERATOR_NOT_WHITELISTED,
    # and SELECT COUNT(*) FROM platform.binding WHERE operator_id=B == 0.

def test_misconfigured_single_operator_refuses():
    # SET flag to single_operator with target=null; mint to A; assert refusal.

def test_flag_change_takes_effect_without_restart():
    # Mint to B (multi_operator) → success
    # SET flag to single_operator with target=A
    # Mint to B again → blocked
```

## Rollback

- Revert migration 007 (the seed row).
- Revert the phase_a node edit.
- Both changes are confined to a single commit; `git revert` is the rollback.

## Risks

- **R1.** If an operator was previously bound and the flag flips to `single_operator` excluding them, **existing bindings are NOT revoked** — only new mints are restricted. This is the correct behaviour (flag is forward-only). Document this in the flag description and in operator-onboarding runbooks.
- **R2.** Race condition: two binding-mint requests arrive simultaneously when the flag is mid-flip. PostgreSQL serialises the flag read per transaction; the slightly-later request sees the newer flag value. Acceptable.
- **R3.** Reading the flag on every binding mint adds one query. Negligible (the path is cold).
