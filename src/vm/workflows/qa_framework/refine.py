"""LLM-grounded refinement plan generator (generic, target-aware in body)."""

from __future__ import annotations

import json
import os

from openai import OpenAI

from vm.workflows.qa_framework.state import QAState


LLM_BASE_URL = os.getenv("VM_LLM_BASE_URL", "http://localhost:11434/v1")
LLM_MODEL    = os.getenv("VM_LLM_MODEL",    "qwen2.5:7b-instruct")
LLM_API_KEY  = os.getenv("VM_LLM_API_KEY",  "not-needed-for-local")

_client = OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=90.0, max_retries=0)


_SYSTEM = """You are a workflow-fidelity refiner for Virtual Marker.

You receive:
  - target phase identifier
  - a graph descriptor (nodes, edges, file paths)
  - QA findings (PASS / FAIL / UNVERIFIABLE per node × per check)
  - live system context (db_schema, code_surface, external_integrations)

You output a concrete markdown refinement plan that lifts fidelity.

Rules:
  - Every recommendation must cite the (node_name, check_kind) finding
    that motivates it.
  - Every recommendation must name the FILE + LINE-LEVEL change needed.
  - Never suggest auto-applying — these are advisory diffs for human
    review.
  - If a node is intentionally not_implemented, recommend the production
    write path needed, not a fake.
  - Group recommendations by node, ordered by fail-count.
  - End with a one-line fidelity-uplift estimate.
"""


def derive_refinement_plan(state: QAState) -> QAState:
    if state.get("error"):
        return {}

    findings = state.get("findings") or []
    failed = [f for f in findings if f.get("verdict") == "fail"]
    unverifiable = [f for f in findings if f.get("verdict") == "unverifiable"]
    descriptor = state.get("graph_descriptor") or {}
    integrations = state.get("external_integrations") or {}
    summary = state.get("summary") or {}
    target = state.get("target") or "?"

    user_msg = f"""{target.upper()} QA findings — summary {json.dumps(summary)}.

# Failed checks ({len(failed)})
```json
{json.dumps(failed, indent=2, default=str)[:8000]}
```

# Unverifiable checks ({len(unverifiable)})
```json
{json.dumps(unverifiable, indent=2, default=str)[:4000]}
```

# Graph descriptor
```json
{json.dumps({"node_count": descriptor.get("node_count"),
             "nodes": [n.get("name") for n in (descriptor.get("nodes") or [])]},
             default=str)}
```

# External integrations
```json
{json.dumps(integrations, indent=2, default=str)[:2000]}
```

Produce the refinement plan now."""

    try:
        resp = _client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user",   "content": user_msg},
            ],
            temperature=0.0,
            max_tokens=2400,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        plan_md = resp.choices[0].message.content or "(LLM returned empty)"
    except Exception as e:
        plan_md = f"# Refinement plan\n\n_LLM call failed: {e}_\n"

    return {"refinement_plan_md": plan_md}
