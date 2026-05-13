"""Typed exceptions for the decision LangGraphs.

Each maps to a specific HTTP status when raised from a node — the router
catches these and translates. Anything else escaping a node is a 500
(unexpected). Keep the set small; new node failures should fit one of
these or earn a new entry with a clear HTTP semantic.
"""

from __future__ import annotations


class DecisionError(RuntimeError):
    """Base for everything the decision runtime raises deliberately."""
    http_status: int = 500


class EventNotFoundError(DecisionError):
    """The requested `credit.limit_event` doesn't exist."""
    http_status = 404


class ChainIntegrityError(DecisionError):
    """`audit.event_log` hash chain is broken at or before the event.

    Trust-first: we do not render a notice off a corrupted audit chain.
    The router returns 422 with the break details — the explanation
    must be issued from a verifiable substrate or not at all.
    """
    http_status = 422

    def __init__(self, message: str, breaks: list[dict] | None = None):
        super().__init__(message)
        self.breaks = breaks or []


class ExplainDisabledError(DecisionError):
    """The explain endpoint is gated by `VM_DECISIONS_REPLAY_ENABLED`."""
    http_status = 503
