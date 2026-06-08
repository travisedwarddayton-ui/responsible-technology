"""Runtime configuration constants.

Centralises defaults that were previously hardcoded across the decision
surface so a deployment retargets them with one env var instead of a code
edit. The PR pilot, for example, sets `VM_DEFAULT_JURISDICTION=US-PR`.
"""

from __future__ import annotations

import os

# Fallback jurisdiction code used only when a request / person carries none.
# Per-rule `jurisdiction_scope` filtering still applies independently in the
# evaluator + governor (belt + braces) — this just sets the default context.
DEFAULT_JURISDICTION = os.getenv("VM_DEFAULT_JURISDICTION", "US-NJ")
