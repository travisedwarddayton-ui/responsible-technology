"""Spec §6.5 — daily merkle-root anchor.

For every UTC day, build a Merkle tree over that day's audit.event_log
row_hashes (in sequence order), record the root in audit.daily_anchor.
Once published externally (notary, blockchain, regulator filing), any
post-hoc tampering with a sealed row breaks verify_anchor.

Tree shape: classic SHA-256 binary Merkle, leaves = row_hash bytes
(decoded from hex), odd levels duplicate the last node ("Bitcoin-style"
padding). Empty days resolve to GENESIS_HASH so the anchor table has a
row for every operating day.

CLI:
  python -m vm.audit.merkle --date 2026-04-30 --record
  python -m vm.audit.merkle --date 2026-04-30 --verify
  python -m vm.audit.merkle --date 2026-04-30           (compute only, no write)

Programmatic:
  compute_anchor(d)  -> {anchor_date, event_count, first_seq, last_seq, merkle_root}
  record_anchor(d)   -> persists into audit.daily_anchor (UPSERT)
  verify_anchor(d)   -> True iff the table's stored root still matches
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Iterable

from vm.audit.hash_chain import GENESIS_HASH
from vm.db import cursor


def _sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def merkle_root(leaves_hex: list[str]) -> str:
    """Bitcoin-style binary Merkle root over hex-encoded SHA-256 leaves."""
    if not leaves_hex:
        return GENESIS_HASH
    level = [bytes.fromhex(h) for h in leaves_hex]
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])  # duplicate last to keep tree balanced
        level = [
            hashlib.sha256(level[i] + level[i + 1]).digest()
            for i in range(0, len(level), 2)
        ]
    return level[0].hex()


@dataclass
class AnchorComputation:
    anchor_date: date
    event_count: int
    first_sequence_no: int | None
    last_sequence_no: int | None
    merkle_root: str

    def to_dict(self) -> dict:
        return {
            "anchor_date":       self.anchor_date.isoformat(),
            "event_count":       self.event_count,
            "first_sequence_no": self.first_sequence_no,
            "last_sequence_no":  self.last_sequence_no,
            "merkle_root":       self.merkle_root,
        }


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    end = datetime(d.year, d.month, d.day, 23, 59, 59, 999_999, tzinfo=timezone.utc)
    return start, end


def compute_anchor(d: date) -> AnchorComputation:
    """Compute the merkle root over UTC day d's audit events. Read-only."""
    start, end = _day_bounds(d)
    with cursor() as cur:
        cur.execute(
            "SELECT sequence_no, row_hash FROM audit.event_log "
            "WHERE occurred_at >= %s AND occurred_at <= %s "
            "ORDER BY sequence_no ASC",
            (start, end),
        )
        rows = cur.fetchall()
    if not rows:
        return AnchorComputation(
            anchor_date=d, event_count=0,
            first_sequence_no=None, last_sequence_no=None,
            merkle_root=GENESIS_HASH,
        )
    leaves = [r["row_hash"] for r in rows]
    return AnchorComputation(
        anchor_date=d,
        event_count=len(rows),
        first_sequence_no=rows[0]["sequence_no"],
        last_sequence_no=rows[-1]["sequence_no"],
        merkle_root=merkle_root(leaves),
    )


def record_anchor(d: date) -> AnchorComputation:
    """Compute + UPSERT into audit.daily_anchor."""
    a = compute_anchor(d)
    with cursor() as cur:
        cur.execute(
            """
            INSERT INTO audit.daily_anchor
              (anchor_date, event_count, first_sequence_no, last_sequence_no,
               merkle_root)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (anchor_date) DO UPDATE
            SET event_count       = EXCLUDED.event_count,
                first_sequence_no = EXCLUDED.first_sequence_no,
                last_sequence_no  = EXCLUDED.last_sequence_no,
                merkle_root       = EXCLUDED.merkle_root,
                updated_at        = now()
            """,
            (
                a.anchor_date, a.event_count,
                a.first_sequence_no, a.last_sequence_no, a.merkle_root,
            ),
        )
    return a


def verify_anchor(d: date) -> tuple[bool, dict]:
    """Re-compute the day's root and compare against the stored anchor row.

    Returns (ok, detail). detail carries 'expected', 'found', 'stored_at'
    so a caller can log a tamper alert.
    """
    a = compute_anchor(d)
    with cursor() as cur:
        cur.execute(
            "SELECT merkle_root, event_count, first_sequence_no, "
            "       last_sequence_no, created_at, updated_at "
            "FROM audit.daily_anchor WHERE anchor_date = %s",
            (d,),
        )
        stored = cur.fetchone()
    if not stored:
        return False, {
            "kind": "missing",
            "anchor_date": d.isoformat(),
            "computed_root": a.merkle_root,
        }
    ok = (
        stored["merkle_root"] == a.merkle_root
        and stored["event_count"] == a.event_count
        and stored["first_sequence_no"] == a.first_sequence_no
        and stored["last_sequence_no"] == a.last_sequence_no
    )
    return ok, {
        "anchor_date":   d.isoformat(),
        "computed_root": a.merkle_root,
        "stored_root":   stored["merkle_root"],
        "computed_count": a.event_count,
        "stored_count":   stored["event_count"],
        "stored_at":      stored["updated_at"].isoformat(),
    }


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="vm.audit.merkle")
    p.add_argument("--date", required=True, help="YYYY-MM-DD (UTC)")
    p.add_argument("--record", action="store_true", help="UPSERT into audit.daily_anchor")
    p.add_argument("--verify", action="store_true", help="re-compute and compare to stored")
    args = p.parse_args(argv)

    d = _parse_date(args.date)

    if args.verify:
        ok, detail = verify_anchor(d)
        print(("✓ ANCHOR OK   " if ok else "✗ ANCHOR FAIL ") + str(detail))
        return 0 if ok else 1

    if args.record:
        a = record_anchor(d)
        print(f"✓ recorded anchor {a.to_dict()}")
        return 0

    a = compute_anchor(d)
    print(a.to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
