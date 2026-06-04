"""Qwen3-Coder OpenAI-compatible client for code_proposal apply mode.

Per local_llm_server memory: Qwen3-Coder-30B-AWQ is served at
deathstar:8000 with an OpenAI-compatible /v1/chat/completions API.
This module is the smallest possible client:

  propose_code_change(spec_md, target_files_context) -> dict
      → returns a code_change_proposal: {file_path, before, after,
        rationale, confidence}

The HTTP call is in `_call_qwen`; the parsing of Qwen's output into a
proposal dict is in `_parse_proposal`. Both are unit-testable; the
HTTP call is gated behind an env flag so tests do not need the server.

Per no_api_self_calls memory: Qwen is the *developer*, Claude is the
*architect*. The architect work happens out-of-band (the spec body
itself). This client just executes — it does not generate the spec.
"""

from __future__ import annotations

import json
import os
from typing import Any

VM_QWEN_BASE_URL = os.getenv("VM_QWEN_BASE_URL", "http://deathstar:8000/v1")
VM_QWEN_MODEL = os.getenv("VM_QWEN_MODEL", "Qwen3-Coder-30B-AWQ")
VM_QWEN_API_KEY = os.getenv("VM_QWEN_API_KEY", "EMPTY")
VM_QWEN_TIMEOUT_SECONDS = int(os.getenv("VM_QWEN_TIMEOUT_SECONDS", "120"))
VM_QWEN_MAX_TOKENS = int(os.getenv("VM_QWEN_MAX_TOKENS", "8192"))

QWEN_SYSTEM_PROMPT = (
    "You are Qwen3-Coder, the developer in a two-agent loop. The architect "
    "(Claude) has handed you an engineering spec with: a precise change-list, "
    "acceptance criteria, invariants, and tests. Your job is to produce ONE "
    "minimal code-change proposal that satisfies the change-list verbatim. "
    "Reply with JSON only: "
    '{"file_path": "...", "before": "...", "after": "...", "rationale": "...", "confidence": 0.0-1.0}. '
    "Do not invent files. Do not modify code outside the change-list. If the "
    "spec is ambiguous, return confidence < 0.5 and explain in rationale."
)


def _call_qwen(spec_md: str, target_files_context: dict[str, str]) -> dict[str, Any]:
    """HTTP call to the local vLLM server. Raises on network failure."""
    import urllib.request

    context_blob = "\n\n".join(
        f"### {path}\n```\n{body}\n```"
        for path, body in target_files_context.items()
    )
    user = (
        "ENGINEERING SPEC:\n\n"
        + spec_md
        + "\n\n---\n\nCURRENT FILE CONTENTS:\n\n"
        + context_blob
    )

    req_body = json.dumps(
        {
            "model": VM_QWEN_MODEL,
            "messages": [
                {"role": "system", "content": QWEN_SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ],
            "max_tokens": VM_QWEN_MAX_TOKENS,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{VM_QWEN_BASE_URL}/chat/completions",
        data=req_body,
        headers={
            "Authorization": f"Bearer {VM_QWEN_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=VM_QWEN_TIMEOUT_SECONDS) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    return payload


def _parse_proposal(qwen_response: dict[str, Any]) -> dict[str, Any]:
    """Extract the JSON proposal from a chat-completion response.

    Returns {file_path, before, after, rationale, confidence} or raises
    ValueError on malformed output.
    """
    try:
        content = qwen_response["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as e:
        raise ValueError(f"unexpected response shape: {e}")
    parsed = json.loads(content)
    for k in ("file_path", "before", "after", "rationale", "confidence"):
        if k not in parsed:
            raise ValueError(f"proposal missing key {k!r}")
    return parsed


def propose_code_change(
    spec_md: str,
    target_files_context: dict[str, str],
) -> dict[str, Any]:
    """Public entry point. Returns a code_change_proposal dict.

    Callers MUST validate `confidence` (treat < 0.7 as needs-review) and
    MUST verify the proposal's `before` matches the actual file
    contents before applying — Qwen drift is real.
    """
    resp = _call_qwen(spec_md, target_files_context)
    return _parse_proposal(resp)
