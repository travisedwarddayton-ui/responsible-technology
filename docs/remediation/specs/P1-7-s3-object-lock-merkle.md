---
spec_id: P1-7
gap_section: "P-3: S3 Object Lock for audit.daily_anchor.external_witness (Spec §6.5 P5)"
priority: P1
item_type: code_proposal
affected_files:
  - src/vm/audit/merkle.py
  - scripts/witness_anchor_to_s3.py   # NEW
  - docs/decisions.md
affected_tests:
  - tests/test_merkle.py
  - tests/test_witness_s3.py   # NEW
blocked_by: []
---

# P1-7 — Push daily merkle anchor to S3 Object Lock

## Problem

`audit.daily_anchor` carries hash-chained merkle roots; the
`external_witness` column is a TEXT waiting for an off-site immutable
URL. Nothing currently writes to S3. P5 ("Immutable Audit Log") in the
spec demands the off-site notarisation; without it the merkle root is
local-only and a sufficiently-privileged operator could tamper with
both the chain AND the anchor table.

## Change-list

### Edit 1 — new `scripts/witness_anchor_to_s3.py`

CLI script invoked by a daily cron (or apscheduler in-app):

```python
# 1. Read latest unwitnessed audit.daily_anchor row.
# 2. Compute the canonical body: anchor_date + merkle_root + event_count +
#    first_sequence_no + last_sequence_no, separated by newlines.
# 3. PUT s3://${VM_WITNESS_BUCKET}/anchors/${anchor_date}.txt
#    with ObjectLockMode=COMPLIANCE and ObjectLockRetainUntilDate=now+7y.
# 4. UPDATE audit.daily_anchor SET external_witness = s3_url,
#    external_witness_at = now() WHERE anchor_date = ?.
# 5. Verify with HEAD-Object that ObjectLockMode is set.
```

Uses `boto3` (already a transitive dep through other dependencies; if
not, add to `pyproject.toml`). All AWS creds from instance role or
env (no hardcoded keys).

### Edit 2 — `src/vm/audit/merkle.py`

Add `verify_anchor_against_s3(anchor_date)` → bool that GETs the S3 URL,
re-computes the canonical body from the DB row, and asserts they match.
Surfaces tampering on EITHER side.

### Edit 3 — `docs/decisions.md`

New ADR record: ADR-019 "Off-site merkle anchor witness via S3 Object Lock
COMPLIANCE mode."

## Acceptance criteria

1. `python3 scripts/witness_anchor_to_s3.py --date 2026-06-04` writes
   the anchor to S3 and updates `external_witness` in PG.
2. Same script run twice for the same date is a no-op (already witnessed).
3. `verify_anchor_against_s3(date)` returns True for a witnessed anchor.
4. Manually mutating the DB row's `merkle_root` causes
   `verify_anchor_against_s3` to return False.
5. S3 object cannot be deleted or overwritten before retention expires
   (Object Lock COMPLIANCE mode).

## Invariants

- I1. `audit.event_log` hash chain still verifies after the witness write.
- I2. `audit.daily_anchor` rows are NOT modified except for
  `external_witness` + `external_witness_at`.
- I3. `test_merkle.py` continues to pass.

## New tests

`tests/test_witness_s3.py` — uses `moto.mock_s3` to fake S3; asserts
the put + retention + verify cycle. No real AWS in CI.

## Rollback

Single script + 1 module addition + 1 ADR. Revert the commit; nothing
in the DB is destructively changed.

## Risks

- **R1.** Object Lock COMPLIANCE mode is irreversible — wrong bucket
  config will retain garbage for 7 years. Mitigation: dedicated
  bucket, IAM policy review, test in staging first.
- **R2.** Cron failure leaves anchors un-witnessed; surface via
  Prometheus alert on `external_witness IS NULL AND anchor_date < today-1`.
