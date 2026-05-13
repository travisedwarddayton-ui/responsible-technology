"""Demo script for ADR-016 — proves both explain URLs work via the
FastAPI app's TestClient (so the dark-launch env flag can be set in
this process without restarting the live uvicorn worker).

Usage inside the container:
    VM_DECISIONS_REPLAY_ENABLED=1 EVENT_ID=<uuid> \
        /opt/venv/bin/python /app/scripts/adr016_demo.py
"""

import os

os.environ.setdefault("VM_DECISIONS_REPLAY_ENABLED", "1")

from fastapi.testclient import TestClient
from vm.service.api import app

c = TestClient(app)
event_id = os.environ["EVENT_ID"]

print("1. POST canonical /v1/decisions/{event_id}/explain")
r = c.post(f"/v1/decisions/{event_id}/explain")
canon = r.json()
print(f"   HTTP {r.status_code}  winning_rule={canon['winning_rule']['id']!r}")
print(f"   notice line 1: {canon['notice'].splitlines()[0]!r}")

print()
print("2. GET audit-shaped alias /v1/audit/limit-event/{event_id}/explain")
r = c.get(f"/v1/audit/limit-event/{event_id}/explain")
alias = r.json()
print(f"   HTTP {r.status_code}  winning_rule={alias['winning_rule']['id']!r}")
print(f"   notice line 1: {alias['notice'].splitlines()[0]!r}")

print()
print("3. Both URLs produce identical state:")
for k in ("notice", "chain_intact", "winning_rule",
          "reason_codes", "citations", "jurisdictions"):
    print(f"   {k:20} match: {canon[k] == alias[k]}")

print()
print("4. Alias 404 on missing event:")
r = c.get("/v1/audit/limit-event/00000000-0000-0000-0000-000000000000/explain")
print(f"   HTTP {r.status_code}")
