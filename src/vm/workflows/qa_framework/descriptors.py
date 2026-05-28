"""Generic graph introspection — works for any compiled LangGraph.

Phase A previously had its own descriptor function; this is the same
code lifted out so Phase B and future phases share it.
"""

from __future__ import annotations

import inspect
from typing import Any

from langgraph.graph.state import CompiledStateGraph


def describe_compiled_graph(g: CompiledStateGraph, state_fields: list[str]) -> dict[str, Any]:
    """Extract nodes + edges + state-field names from a compiled graph.

    state_fields comes from the target's State TypedDict
    (caller-supplied because the graph framework doesn't expose the
    target state shape from a CompiledStateGraph).
    """
    nodes: list[dict[str, Any]] = []
    for name, pregel_node in g.nodes.items():
        fn = getattr(pregel_node, "bound", None) or getattr(pregel_node, "node", None)
        target = fn
        for _ in range(8):
            if hasattr(target, "func"):
                target = target.func
            elif hasattr(target, "afunc") and target.afunc is not None:
                target = target.afunc
            elif callable(target) and not hasattr(target, "func"):
                break
            else:
                break
        qualname = getattr(target, "__qualname__", str(target))
        module = getattr(target, "__module__", "?")
        file = "?"
        try:
            file = inspect.getsourcefile(target) or "?"
        except Exception:
            pass
        nodes.append({"name": name, "fn": f"{module}.{qualname}", "file": file})

    edges: list[tuple[str, str]] = []
    builder = getattr(g, "builder", None)
    raw_edges = getattr(builder, "edges", None) if builder is not None else None
    if raw_edges:
        if isinstance(raw_edges, dict):
            for src, dsts in raw_edges.items():
                if isinstance(dsts, (list, set, tuple)):
                    for d in dsts:
                        edges.append((str(src), str(d)))
                else:
                    edges.append((str(src), str(dsts)))
        else:
            for pair in raw_edges:
                try:
                    src, dst = pair
                    edges.append((str(src), str(dst)))
                except Exception:
                    continue

    raw_cond = getattr(builder, "branches", None) if builder is not None else None
    if raw_cond:
        try:
            for src, branch_map in raw_cond.items():
                for branch_name, branch in (branch_map or {}).items():
                    ends = getattr(branch, "ends", None) or {}
                    for label, dst in ends.items():
                        edges.append((str(src), f"[{branch_name}={label}]->{dst}"))
        except Exception:
            pass

    # Surface whether a checkpointer is attached — load-bearing for the
    # terminal_with_checkpointer audit posture's correctness.
    checkpointer = getattr(g, "checkpointer", None)
    has_checkpointer = checkpointer is not None
    checkpointer_type = type(checkpointer).__name__ if has_checkpointer else None

    return {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "state_fields": list(state_fields),
        "has_checkpointer": has_checkpointer,
        "checkpointer_type": checkpointer_type,
    }
