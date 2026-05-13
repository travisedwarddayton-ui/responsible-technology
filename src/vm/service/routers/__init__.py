"""FastAPI routers for the Virtual Marker decision service.

Empty in commit 1 — the existing routes still live in `vm/service/api.py`.
Commit 2 introduces `decisions.py` (`POST /v1/decisions/{event_id}/explain`).
Subsequent commits migrate the wallet endpoints out of `api.py` into
`wallets.py` for readability; `api.py` becomes the thin router-mounting
shell.
"""
