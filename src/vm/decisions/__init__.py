"""LangGraph-backed decision runtimes (ADR-015).

Each compiled artifact in this package is a `langgraph.graph.StateGraph`
built from the FalkorDB `:Rule` subgraph + edges (`READS`, `MUTATES`,
`CARRIES`, `GOVERNED_BY`, `CITES`, `SUPERSEDES`). The same compiled graph
runs in three modes:

  - **LIVE**     — commit + audit + checkpoint (hot path)
  - **SIMULATE** — skip writes, return shadow Decision (dry-run)
  - **REPLAY**   — load checkpoint, render trace (ECOA explain)

This commit ships only the typed state contracts in `state.py`. The
compiled graphs (`explain.py`, `decide.py`, `simulate.py`) land in the
follow-up commit. See `docs/decisions.md` ADR-015 for the trust contract
this package enforces.
"""
