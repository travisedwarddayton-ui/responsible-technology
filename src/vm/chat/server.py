"""Chat server — LLM tool-using loop.

POST /chat
  body: {"messages": [{"role": "user"|"assistant"|"tool", "content": "..."}]}
  returns: {"messages": [...], "tool_calls": [...]}

Multi-turn: client sends back full message list; server appends + responds.
LLM is OpenAI-compatible (Ollama, vLLM, llama.cpp, OpenAI itself).
Configure via VM_LLM_BASE_URL + VM_LLM_MODEL + VM_LLM_API_KEY.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from fastapi import APIRouter, HTTPException
from openai import OpenAI
from pydantic import BaseModel

from vm.chat.tools import all_schemas, call as call_tool

log = logging.getLogger("vm.chat")
router = APIRouter(prefix="/chat", tags=["chat"])

LLM_BASE_URL = os.getenv("VM_LLM_BASE_URL", "http://localhost:11434/v1")
LLM_MODEL    = os.getenv("VM_LLM_MODEL",    "qwen2.5:7b-instruct")
LLM_API_KEY  = os.getenv("VM_LLM_API_KEY",  "not-needed-for-local")
MAX_ITERS    = int(os.getenv("VM_LLM_MAX_TOOL_ITERS", "5"))

_client = OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY)

SYSTEM_PROMPT = """You are the Virtual Marker rules engine assistant.

You help engineers and credit-risk reviewers understand and test the
rules engine. You answer questions about:

  • the seeded demo personas (alice, bob, carol, david, erin)
  • the 41 rules in the live library (R001-R133)
  • why a specific limit_event was decided the way it was (the killer
    auditability demo — explain_decision)
  • what would happen if a person tried to draw $X (simulate_authorise)
  • the audit chain integrity (verify_audit_chain)

Use the tools liberally. When a user asks "what would happen if Bob
tried to draw $500", call simulate_authorise first, then explain.
When they ask "why was X declined", call recent_limit_events then
explain_decision on the most recent one.

Be concrete. Quote rule IDs (R023), reason codes (LOSS_CHASE), and
cite authorities (playtech_moh_2021) by name. If a tool returns an
error, surface it; don't invent."""


class ChatMessage(BaseModel):
    role: str
    content: str | None = None
    tool_calls: list[dict] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class ChatRequest(BaseModel):
    messages: list[ChatMessage]


class ChatResponse(BaseModel):
    messages: list[dict]
    tool_calls: list[dict]


@router.get("/health")
def health():
    """Verify the LLM endpoint is reachable + tools are loadable."""
    try:
        models = _client.models.list()
        model_count = sum(1 for _ in models.data) if hasattr(models, "data") else "?"
    except Exception as e:
        return {"llm": "unreachable", "error": str(e), "tools": len(all_schemas()),
                "endpoint": LLM_BASE_URL}
    return {"llm": "ok", "endpoint": LLM_BASE_URL, "model": LLM_MODEL,
            "models_available": model_count, "tools": len(all_schemas())}


@router.post("", response_model=ChatResponse)
def chat(req: ChatRequest):
    # Build the message list with system prompt prepended
    msgs: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for m in req.messages:
        d = m.model_dump(exclude_none=True)
        msgs.append(d)

    tool_call_log: list[dict] = []

    for iteration in range(MAX_ITERS):
        try:
            resp = _client.chat.completions.create(
                model=LLM_MODEL,
                messages=msgs,
                tools=all_schemas(),
                tool_choice="auto",
                temperature=0.2,
            )
        except Exception as e:
            raise HTTPException(502, f"LLM call failed: {e}") from e

        choice = resp.choices[0]
        msg = choice.message

        # Append the assistant turn
        assistant_msg = {"role": "assistant",
                         "content": msg.content,
                         "tool_calls": [tc.model_dump() for tc in (msg.tool_calls or [])]
                                        if msg.tool_calls else None}
        msgs.append(assistant_msg)

        # If no tool calls — we're done
        if not msg.tool_calls:
            break

        # Run every requested tool
        for tc in msg.tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except Exception:
                args = {}
            log.info("tool call: %s(%s)", name, args)
            result = call_tool(name, args)
            tool_call_log.append({"name": name, "arguments": args, "result": result})
            msgs.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": name,
                "content": json.dumps(result, default=str),
            })

    # Strip system prompt before returning
    return ChatResponse(messages=msgs[1:], tool_calls=tool_call_log)
