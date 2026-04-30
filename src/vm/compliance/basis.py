"""Spec §6.1 — lawful-basis catalog access.

Every personal-data read inside Virtual Marker MUST resolve a lawful basis
through `get_basis(table, purpose)` before processing. The catalog is
source-of-truthed in `ontology/compliance/processing_basis.yaml` and
mirrored into `compliance.processing_basis`. This module reads from the
mirrored table so the prod runtime never needs the YAML on disk.

Use:
    >>> b = get_basis("identity.person", "kyc_verification")
    >>> b.lawful_basis
    'legal_obligation'
    >>> b.dpia_required
    False
    >>> b.retention_days
    2555

Misses raise BasisLookupError — the policy is fail-closed: if you can't
name the basis, you're not allowed to process the data.
"""
from __future__ import annotations

import pathlib
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import yaml

from vm.db import cursor

VALID_BASES = frozenset({
    "consent", "contract", "legal_obligation",
    "vital_interests", "public_task", "legitimate_interests",
})


class BasisLookupError(LookupError):
    """No catalog entry for the (table, purpose) pair — fail-closed."""


@dataclass(frozen=True)
class ProcessingBasis:
    table_name: str
    purpose: str
    lawful_basis: str
    retention_days: int
    dpia_required: bool
    citation: str | None
    notes: str | None

    def __post_init__(self) -> None:
        if self.lawful_basis not in VALID_BASES:
            raise ValueError(
                f"unknown lawful_basis {self.lawful_basis!r} "
                f"(must be one of {sorted(VALID_BASES)})"
            )


def _from_row(row: dict[str, Any]) -> ProcessingBasis:
    return ProcessingBasis(
        table_name=row["table_name"],
        purpose=row["purpose"],
        lawful_basis=row["lawful_basis"],
        retention_days=row["retention_days"],
        dpia_required=row["dpia_required"],
        citation=row.get("citation"),
        notes=row.get("notes"),
    )


def get_basis(table: str, purpose: str) -> ProcessingBasis:
    """Resolve the basis for one (table, purpose). Raises BasisLookupError on miss."""
    with cursor() as cur:
        cur.execute(
            "SELECT table_name, purpose, lawful_basis::text AS lawful_basis, "
            "       retention_days, dpia_required, citation, notes "
            "FROM compliance.processing_basis "
            "WHERE table_name = %s AND purpose = %s",
            (table, purpose),
        )
        row = cur.fetchone()
    if not row:
        raise BasisLookupError(
            f"no lawful basis registered for ({table!r}, {purpose!r}). "
            "Add an entry in ontology/compliance/processing_basis.yaml "
            "before processing this data."
        )
    return _from_row(row)


def list_bases(*, table: str | None = None) -> list[ProcessingBasis]:
    sql = (
        "SELECT table_name, purpose, lawful_basis::text AS lawful_basis, "
        "       retention_days, dpia_required, citation, notes "
        "FROM compliance.processing_basis"
    )
    params: list[Any] = []
    if table:
        sql += " WHERE table_name = %s"
        params.append(table)
    sql += " ORDER BY table_name, purpose"
    with cursor() as cur:
        cur.execute(sql, params)
        return [_from_row(r) for r in cur.fetchall()]


def load_catalog_from_yaml(yaml_path: pathlib.Path) -> int:
    """UPSERT every entry from the YAML catalog into compliance.processing_basis.

    Returns the row count after upsert. Idempotent — bootstrap calls this.
    """
    doc = yaml.safe_load(yaml_path.read_text())
    entries = (doc or {}).get("processing_bases", []) or []
    with cursor() as cur:
        for e in entries:
            if e.get("lawful_basis") not in VALID_BASES:
                raise ValueError(
                    f"{yaml_path}: bad lawful_basis {e.get('lawful_basis')!r} "
                    f"for ({e.get('table')}, {e.get('purpose')})"
                )
            cur.execute(
                """
                INSERT INTO compliance.processing_basis
                  (table_name, purpose, lawful_basis, retention_days,
                   dpia_required, citation, notes)
                VALUES (%s, %s, %s::compliance.lawful_basis_t, %s, %s, %s, %s)
                ON CONFLICT (table_name, purpose) DO UPDATE
                SET lawful_basis   = EXCLUDED.lawful_basis,
                    retention_days = EXCLUDED.retention_days,
                    dpia_required  = EXCLUDED.dpia_required,
                    citation       = EXCLUDED.citation,
                    notes          = EXCLUDED.notes,
                    updated_at     = now()
                """,
                (
                    e["table"], e["purpose"], e["lawful_basis"],
                    int(e["retention_days"]),
                    bool(e.get("dpia_required", False)),
                    e.get("citation"), e.get("notes"),
                ),
            )
        cur.execute("SELECT count(*) AS c FROM compliance.processing_basis")
        return int(cur.fetchone()["c"])
