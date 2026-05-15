"""Governor node implementations (ADR-018).

Three modules, one logical role each:
    loaders     — populate the LOADED region of GovernorState
    regulators  — populate the REGULATED region
    effects     — populate the EFFECTS region + commit / propagate
"""
