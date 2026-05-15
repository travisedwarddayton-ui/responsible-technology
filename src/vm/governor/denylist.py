"""is_denied — emergency-cutout denylist for ADR-018 C18.

In C17 the path was decided per-binding by an ALLOWLIST in
vm_platform: presence on the list = governor primary, absence = the
C16 langgraph-primary fallback. C18 flips that polarity: the governor
is now the unconditional production primary for /webhooks/i2c/decision.
A denylist exists for one purpose only — cutting one bad binding out
of the new path without rolling back C18.

The denylist is intentionally env-var-driven, not DB-backed:
  · The operator wants to revoke trust in a binding NOW (not within
    a 5s cache TTL).
  · A bad governor deploy may also break the read path against
    vm_platform; the cutout must not depend on the same surface that
    failed.
  · A denylist entry is a "we found a regression on this binding"
    moment, not a steady-state per-tenant configuration. Restarts
    are acceptable.

Denied bindings fall back to the legacy Evaluator path (which we keep
warm in the module — same instance used for the evaluator-shadow
comparison). The fallback declines via a DECLINE_WITH_REASON with
reason_code=GOVERNOR_DENYLISTED so a regulator can see WHY a request
wasn't governed.

Format:
    VM_GOVERNOR_DENYLIST=<uuid>,<uuid>,<uuid>

Empty / unset = no denials. Whitespace stripped; case-insensitive
match against canonical UUID form.
"""

from __future__ import annotations

import logging
import os
from uuid import UUID

log = logging.getLogger("vm.governor.denylist")


def _parse_denylist(raw: str | None) -> frozenset[str]:
    """Parse VM_GOVERNOR_DENYLIST. Invalid UUIDs are dropped + logged.

    Drops over reject because a typo in env var shouldn't crash the
    process at import time — we want startup to succeed and the
    operator's other denials to still apply.
    """
    if not raw:
        return frozenset()
    out: set[str] = set()
    for token in raw.split(","):
        s = token.strip().lower()
        if not s:
            continue
        try:
            out.add(str(UUID(s)))
        except (ValueError, AttributeError):
            log.warning("VM_GOVERNOR_DENYLIST: ignoring invalid UUID %r", token)
    return frozenset(out)


# Resolved at module import. Module is reloaded on process restart;
# operator updates VM_GOVERNOR_DENYLIST → restart → new set takes effect.
_DENYLIST: frozenset[str] = _parse_denylist(os.getenv("VM_GOVERNOR_DENYLIST"))


def is_denied(binding_id: UUID | str) -> bool:
    """Is `binding_id` on the emergency denylist?

    Cheap: set membership against a frozenset. Fail-closed: any error
    returns False (i.e., the request goes through the governor —
    matching the C18 default). A denylist read failure is NOT a
    decline trigger; the governor IS the default surface.
    """
    try:
        return str(binding_id).lower() in _DENYLIST
    except Exception as e:
        log.warning("is_denied raised on %s: %s", binding_id, e)
        return False


def _refresh_for_tests(raw: str | None) -> None:
    """Test seam — re-parse VM_GOVERNOR_DENYLIST without restarting the
    interpreter. Never called from production code. Mutates the
    module-global _DENYLIST so the helper above sees the new set."""
    global _DENYLIST
    _DENYLIST = _parse_denylist(raw)
