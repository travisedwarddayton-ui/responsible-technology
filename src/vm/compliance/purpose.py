"""Spec §6.2 — purpose binding.

Every read against a purpose-bound personal-data table MUST set
`vm.purpose` on its transaction before the SELECT runs. The RLS policy
in compliance.processing_basis answers, for that purpose: do we have a
lawful basis registered? If not, the policy returns zero rows
(deny-by-default).

Pattern:

    from vm.db import cursor
    from vm.compliance.purpose import with_purpose

    with cursor() as cur, with_purpose(cur, "consumer_credit_decision"):
        cur.execute("SELECT ... FROM identity.person ...")

`with_purpose` validates the purpose against compliance.processing_basis
on entry — unknown purposes raise UnknownPurposeError so call sites can't
launder a query through an unregistered purpose string.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator


class UnknownPurposeError(LookupError):
    """The purpose string isn't registered for any table — fail-closed."""


def _purpose_is_registered(cur, purpose: str) -> bool:
    cur.execute(
        "SELECT 1 FROM compliance.processing_basis WHERE purpose = %s LIMIT 1",
        (purpose,),
    )
    return cur.fetchone() is not None


@contextmanager
def with_purpose(cur, purpose: str) -> Iterator[None]:
    """SET LOCAL vm.purpose for the cursor's open transaction.

    Validates that the purpose is registered in compliance.processing_basis;
    raises UnknownPurposeError otherwise. SET LOCAL means the binding
    auto-resets at txn end — no leakage across requests.
    """
    if not purpose:
        raise ValueError("purpose must be a non-empty string")
    if not _purpose_is_registered(cur, purpose):
        raise UnknownPurposeError(
            f"purpose {purpose!r} is not registered in compliance.processing_basis. "
            "Add a (table, purpose) row before binding it on a query."
        )
    # set_config returns text; using SET LOCAL via execute keeps it on this txn
    cur.execute("SELECT set_config('vm.purpose', %s, true)", (purpose,))
    try:
        yield
    finally:
        # SET LOCAL auto-resets at COMMIT/ROLLBACK; explicit reset for early-exit safety.
        try:
            cur.execute("SELECT set_config('vm.purpose', '', true)")
        except Exception:
            pass


def current_purpose(cur) -> str | None:
    cur.execute("SELECT current_setting('vm.purpose', true) AS p")
    row = cur.fetchone()
    if not row:
        return None
    p = row.get("p") if isinstance(row, dict) else row[0]
    return p if p else None
