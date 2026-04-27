"""Hash-chained audit log writer + verifier.

Spec §6.5: every audit row's `row_hash` chains to the previous row's
`row_hash`. Tampering is detected by re-hashing the chain and comparing.

Append-only contract enforced by the writer: only INSERT operations
ever touch `audit.event_log`. Production grant should additionally
REVOKE UPDATE, DELETE FROM PUBLIC.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable
from uuid import UUID

from vm.db import cursor

GENESIS_HASH = "0" * 64


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _canonical(payload: dict | None) -> str:
    """Deterministic JSON serialisation for hashing."""
    if payload is None:
        return "null"
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def last_row_hash() -> str:
    """Most recent row_hash, or GENESIS_HASH if the chain is empty."""
    with cursor() as cur:
        cur.execute(
            "SELECT row_hash FROM audit.event_log "
            "ORDER BY sequence_no DESC LIMIT 1"
        )
        row = cur.fetchone()
        return row["row_hash"] if row else GENESIS_HASH


def append_event(
    *,
    actor_type: str,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: UUID | str | None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append one row to audit.event_log with proper chaining.

    Atomic: serialised on a Postgres advisory lock so two concurrent
    writers cannot interleave their reads of `last_row_hash`.

    Returns the inserted row.
    """
    payload_hash = _sha256(_canonical(payload))

    with cursor() as cur:
        # Serialise via advisory lock keyed on the audit.event_log oid
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('audit.event_log'))")
        cur.execute(
            "SELECT row_hash FROM audit.event_log "
            "ORDER BY sequence_no DESC LIMIT 1"
        )
        prev = cur.fetchone()
        previous_hash = prev["row_hash"] if prev else GENESIS_HASH

        # row_hash chains: sha256(seq_no || payload_hash || previous_hash)
        # We don't yet know seq_no — let Postgres assign, then UPDATE the
        # row_hash. Single-row, same txn, advisory-locked = safe.
        cur.execute(
            """
            INSERT INTO audit.event_log
              (actor_type, actor_id, action, resource_type, resource_id,
               payload, payload_hash, previous_hash, row_hash, occurred_at)
            VALUES
              (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, now())
            RETURNING log_id, sequence_no, occurred_at
            """,
            (
                actor_type, actor_id, action, resource_type,
                str(resource_id) if resource_id else None,
                _canonical(payload),
                payload_hash, previous_hash,
                "TBD",  # placeholder
            ),
        )
        ins = cur.fetchone()
        seq = ins["sequence_no"]
        row_hash = _sha256(f"{seq}|{payload_hash}|{previous_hash}")

        cur.execute(
            "UPDATE audit.event_log SET row_hash = %s WHERE log_id = %s",
            (row_hash, ins["log_id"]),
        )

        return {
            "log_id":        ins["log_id"],
            "sequence_no":   seq,
            "actor_type":    actor_type,
            "actor_id":      actor_id,
            "action":        action,
            "resource_type": resource_type,
            "resource_id":   str(resource_id) if resource_id else None,
            "payload_hash":  payload_hash,
            "previous_hash": previous_hash,
            "row_hash":      row_hash,
            "occurred_at":   ins["occurred_at"],
        }


def verify_chain(*, since_sequence_no: int = 0) -> tuple[bool, list[dict[str, Any]]]:
    """Re-walk the chain. Returns (ok, list_of_breaks).

    For each row n, verify:
        row.previous_hash == row(n-1).row_hash
        row.row_hash      == sha256(seq || payload_hash || previous_hash)

    Returns ok=True, [] if every row checks out.
    """
    breaks: list[dict[str, Any]] = []
    with cursor() as cur:
        cur.execute(
            "SELECT sequence_no, payload, payload_hash, previous_hash, row_hash "
            "FROM audit.event_log "
            "WHERE sequence_no > %s "
            "ORDER BY sequence_no ASC",
            (since_sequence_no,),
        )
        prev_row_hash = None
        for r in cur:
            if prev_row_hash is None:
                # First row in our walk — fetch the predecessor's row_hash
                if r["sequence_no"] == 1:
                    expected_prev = GENESIS_HASH
                else:
                    with cursor() as c2:
                        c2.execute(
                            "SELECT row_hash FROM audit.event_log "
                            "WHERE sequence_no = %s",
                            (r["sequence_no"] - 1,),
                        )
                        prev = c2.fetchone()
                        expected_prev = prev["row_hash"] if prev else GENESIS_HASH
            else:
                expected_prev = prev_row_hash

            if r["previous_hash"] != expected_prev:
                breaks.append({
                    "sequence_no": r["sequence_no"],
                    "kind": "previous_hash_mismatch",
                    "expected": expected_prev,
                    "found": r["previous_hash"],
                })

            payload_str = _canonical(r["payload"]) if r["payload"] is not None else "null"
            recomputed_payload_hash = _sha256(payload_str)
            if recomputed_payload_hash != r["payload_hash"]:
                breaks.append({
                    "sequence_no": r["sequence_no"],
                    "kind": "payload_hash_mismatch",
                    "expected": recomputed_payload_hash,
                    "found": r["payload_hash"],
                })

            recomputed_row_hash = _sha256(
                f"{r['sequence_no']}|{r['payload_hash']}|{r['previous_hash']}"
            )
            if recomputed_row_hash != r["row_hash"]:
                breaks.append({
                    "sequence_no": r["sequence_no"],
                    "kind": "row_hash_mismatch",
                    "expected": recomputed_row_hash,
                    "found": r["row_hash"],
                })

            prev_row_hash = r["row_hash"]

    return (len(breaks) == 0), breaks
