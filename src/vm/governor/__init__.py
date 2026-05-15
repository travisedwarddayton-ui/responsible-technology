"""The Regulatory Governor (ADR-018) — the patent's regulatory function
captured as a single compiled LangGraph with many entry/exit doors.

Public API:

    from vm.governor import (
        GovernorState,
        get_governor_graph,
        regulate,                 # one-call convenience
        compute_compiled_artifact_id,
    )

What this module is NOT:
    · It is NOT a wrapper around vm.evaluator. The rule-sweep code in
      vm.governor.nodes.regulators is a FRESH independent implementation
      so the differential ledger between governor and Evaluator is a real
      regression catcher (not zero by construction).
    · It is NOT four sibling graphs. It is ONE graph; phase B/C/simulate
      are entry adapters and exit adapters around the SAME core nodes.

Strangler migration (multi-commit):
    · C15 (this commit): build the governor skeleton, prove
                          differential parity with Evaluator via a corpus
    · C16: route POST /webhooks/i2c/decision through the governor in
            shadow mode behind VM_GOVERNOR_HOT_PATH=on
    · C17: route POST /webhooks/i2c/transaction-posted through it
    · C18: route POST /v1/decisions/simulate through it
    · C19: implement propagate node (Phase D — fan-out webhooks)
"""

from vm.governor.state     import GovernorState                      # noqa: F401
from vm.governor.artifact  import compute_compiled_artifact_id        # noqa: F401
from vm.governor.graph     import get_governor_graph, regulate        # noqa: F401
from vm.governor.promotion import is_promoted                         # noqa: F401
from vm.governor.denylist  import is_denied                           # noqa: F401
