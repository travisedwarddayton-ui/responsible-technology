"""Remediation graph nodes — grouped by lifecycle stage.

  lifecycle.py — load/extract/classify/prioritize, tier dispatcher,
                 fan-out, aggregate, summarize, PR open
  routing.py   — route_by_type + the 5 routing-target nodes
  verify.py    — verify, gate_invariants, refine_loop
  audit.py     — record_success, emit_audit, quarantine

In dry-run mode the routing-target nodes produce a verify_plan and stop
before applying; verify.py produces a verify_plan describing what would
have run. No working-tree writes happen in dry-run.
"""
