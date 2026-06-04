---
spec_id: P0-1
gap_section: "Patent Claim 1 steps (d)-(g)"
priority: P0
item_type: code_proposal
affected_files:
  - src/vm/service/api.py
affected_tests:
  - tests/test_authorise_waterfall.py   # NEW
  - tests/test_simulate_endpoint.py     # may need update if it asserts old behavior
blocked_by: []
---

# P0-1 — Implement claim 1 cash-then-credit waterfall in `/authorise`

## Problem

`POST /v1/wallets/{binding_id}/authorise` (api.py:152-232) is credit-only. The patent's claim 1 steps (d)-(g) describe a cash-then-credit waterfall:

- (d) Compare cost **S** to cash balance **C**.
- (e) If `S ≤ C`: debit cash, authorise, skip to (h).
- (f) Otherwise compare `S−C` to credit balance **X**.
- (g) If `S−C ≤ X`: zero the cash, draw the shortfall from credit (new `X = C + X − S`), authorise.

Currently the handler reads `credit.facility` and calls `_evaluator.decide()` with the **full stake** — `wallet.account` cash is never consulted, and the drawdown is always written for the full `S`.

## Change-list (file:line)

### `src/vm/service/api.py:152-232` — restructure `authorise()`

Insert a cash-then-credit waterfall AFTER existing Tier-1/2 evaluator gating (RG rules must still run first — claim 1 does not override welfare-pre-empts-commerce per spec P3).

Final ordering for `authorise()`:

1. `_principal()` + scope check `authorise_bet` (unchanged, l.158-160).
2. `facility = _facility_for(p.person_id)` (unchanged, l.162-164).
3. `if facility["status"] == "frozen"` → DECLINE FACILITY_FROZEN (unchanged, l.166-167).
4. `_evaluator.decide(...)` with `event_ctx={"drawdown": {"amount": float(req.stake)}}` (unchanged, l.169-174) — runs Tier-1/2 against the full S, because welfare rules apply regardless of funding source.
5. Hard-decline branch (block_drawdown/revoke/freeze) — DECLINE (unchanged, l.177-187).
6. Soft-signal branch (alert/require_review/decrease) — record; **continue to waterfall** (changed: currently returns DECLINE_WITH_REASON without executing the waterfall; the waterfall must still execute on soft signals because the bet IS authorised per ADR-016).
7. **NEW: cash-then-credit waterfall** (see §Algorithm below).
8. Existing audit + AUTHORISE response (adapt to new fields: `funding_source`, `cash_debited`, `credit_drawn`, `new_available_credit`).

### Algorithm (insert at api.py:210, replacing the existing drawdown-only block)

```python
# Step (d) — read cash balance C in the bet currency
with cursor() as cur:
    cur.execute(
        "SELECT account_id, available_balance "
        "FROM wallet.account "
        "WHERE person_id = %s AND account_type = 'cash' "
        "  AND currency = %s AND status = 'active' "
        "FOR UPDATE",
        (str(p.person_id), req.currency),
    )
    cash_row = cur.fetchone()
    cash_account_id = cash_row["account_id"] if cash_row else None
    C = Decimal(cash_row["available_balance"]) if cash_row else Decimal(0)
    S = req.stake
    X = Decimal(facility.get("available_credit", 0))

    # Steps (e)-(g) — compute the waterfall
    if S <= C:
        cash_debit   = S
        credit_draw  = Decimal(0)
        funding      = "cash"
    elif (S - C) <= X:
        cash_debit   = C            # zero the cash account
        credit_draw  = S - C        # draw the shortfall
        funding      = "mixed" if C > 0 else "credit"
    else:
        # Step (h) — cannot fund the bet
        return {"decision": "DECLINE", "reason_code": "INSUFFICIENT_FUNDS"}

    txn_id = uuid4()

    # Atomic writes within the same cursor/transaction
    if cash_debit > 0:
        cur.execute(
            "INSERT INTO wallet.ledger_entry "
            "(transaction_id, account_id, direction, amount, currency, "
            " entry_type, reference_type, reference_id, operator_id) "
            "VALUES (%s, %s, 'debit', %s, %s, 'bet_stake', "
            "        'activity.bet', %s, %s)",
            (str(txn_id), str(cash_account_id), float(cash_debit),
             req.currency, str(req.bet_id), str(p.operator_id)),
        )
        cur.execute(
            "UPDATE wallet.account "
            "SET available_balance = available_balance - %s, "
            "    balance = balance - %s "
            "WHERE account_id = %s",
            (float(cash_debit), float(cash_debit), str(cash_account_id)),
        )

    drawdown_id = uuid4()
    if credit_draw > 0:
        cur.execute(
            "INSERT INTO credit.drawdown "
            "(drawdown_id, facility_id, amount, operator_id, bet_id, drawn_at) "
            "VALUES (%s, %s, %s, %s, %s, now())",
            (str(drawdown_id), str(facility["facility_id"]),
             float(credit_draw), str(p.operator_id), str(req.bet_id)),
        )
        cur.execute(
            "UPDATE credit.facility "
            "SET available_credit = available_credit - %s, "
            "    outstanding_balance = outstanding_balance + %s "
            "WHERE facility_id = %s",
            (float(credit_draw), float(credit_draw),
             str(facility["facility_id"])),
        )

new_X = X - credit_draw   # patent: C + X − S  (when cash_debit==C, credit_draw==S−C)

audit = append_event(
    actor_type="operator", actor_id=str(p.operator_id),
    action="DRAWDOWN_AUTHORISED",
    resource_type="activity.bet", resource_id=req.bet_id,
    payload={
        "bet_id": str(req.bet_id),
        "stake": str(S),
        "cash_debited": str(cash_debit),
        "credit_drawn": str(credit_draw),
        "funding_source": funding,
        "new_available_credit": str(new_X),
        "binding_id": binding_id,
    },
)
return {
    "decision": "AUTHORISE",
    "bet_id": str(req.bet_id),
    "drawdown_id": str(drawdown_id) if credit_draw > 0 else None,
    "cash_debited": str(cash_debit),
    "credit_drawn": str(credit_draw),
    "funding_source": funding,
    "new_available_credit": str(new_X),
    "audit_sequence_no": audit["sequence_no"],
}
```

### Notes

- The `FOR UPDATE` on `wallet.account` plus single-cursor transaction gives row-level atomicity for the cash+credit writes. If the operator request retries, the transaction will replay against the new balance — which is correct.
- If no cash account exists, `C = 0` and behaviour collapses to the existing credit-only path — preserves backward compatibility for any operator that hasn't funded a cash wallet.
- `funding_source` is added to the response; `activity.bet.funding_source` is populated by the operator on `/settle`, so the response field is informational (operators can echo it back).

## Acceptance criteria

1. Given person with cash=$50, X=$100, stake=$30 → `AUTHORISE`, `cash_debited=30`, `credit_drawn=0`, `funding_source=cash`, new cash=$20, X unchanged.
2. Given cash=$50, X=$100, stake=$75 → `AUTHORISE`, `cash_debited=50`, `credit_drawn=25`, `funding_source=mixed`, new cash=$0, new X=$75.
3. Given cash=$50, X=$100, stake=$150 → `AUTHORISE`, `cash_debited=50`, `credit_drawn=100`, `funding_source=mixed`, new cash=$0, new X=$0.
4. Given cash=$50, X=$100, stake=$200 → `DECLINE`, `reason_code=INSUFFICIENT_FUNDS`, no writes.
5. Given cash=$0, X=$100, stake=$50 → `AUTHORISE`, `cash_debited=0`, `credit_drawn=50`, `funding_source=credit`, X=$50.
6. Given cash=$50 but facility frozen → `DECLINE FACILITY_FROZEN`, no writes.
7. Given Tier-1 hard rule fires (self-excluded) → `DECLINE` with rule reason_code, no writes, regardless of cash balance (welfare pre-empts).
8. Given Tier-2 soft signal fires (alert) → still executes waterfall and returns `AUTHORISE` with `soft_effect` field per ADR-016 (NOT DECLINE_WITH_REASON — the bet clears).
9. Atomicity: if either INSERT/UPDATE raises, no partial state — the cursor's transaction rolls back.

## Invariants (must remain true)

- I1. `tests/test_engine_ordering.py` — Tier-1 still runs before Tier-2 still runs before waterfall.
- I2. `tests/test_decision_corpus_invariant.py` — `_evaluator.decide()` output is byte-equal for the unchanged corpus (we changed the **handler**, not the evaluator).
- I3. `tests/test_live_graph_matches_evaluator.py` — live graph still matches evaluator for credit-only flows.
- I4. `tests/test_replay.py` — past `credit.limit_event` rows still replay identically (no schema migration; only handler logic changed).
- I5. `audit.event_log` chain still verifies — the `append_event` shape is unchanged.
- I6. `wallet.ledger_entry` double-entry: every cash debit produces ONE row with `direction='debit'`, `entry_type='bet_stake'`, `amount > 0`. The matching credit (operator side) is logged on /settle, not /authorise (consistent with existing topology where the operator's wallet is external).

## New tests

`tests/test_authorise_waterfall.py` — 9 test functions, one per acceptance criterion. Fixture seeds a person + facility + cash account. Asserts on response body, `wallet.account.available_balance`, `credit.facility.available_credit`, and `wallet.ledger_entry` row count.

## Rollback

- Single file change in `api.py`; revert the commit restores credit-only behaviour.
- No schema change; no migration to undo.
- If discovered post-deploy, set `VM_AUTHORISE_WATERFALL_DISABLED=1` env var to short-circuit to legacy path (add a one-line feature flag in the handler).

## Risks

- **R1.** Operators that previously received `drawdown_id` on every AUTHORISE will now get `null` when `funding_source=cash`. Mitigation: response shape is additive (new fields); `drawdown_id` is nullable. Document the change in operator API release notes.
- **R2.** Race condition if same person authorises concurrently on two operators. The `FOR UPDATE` on `wallet.account` serialises within a row. The `credit.facility` UPDATE is also atomic. PostgreSQL gives us serialisable behaviour for the txn.
- **R3.** Soft-signal branch now executes the waterfall whereas it previously returned without one. This is a behavioural change requiring ADR-016 amendment or addendum.
