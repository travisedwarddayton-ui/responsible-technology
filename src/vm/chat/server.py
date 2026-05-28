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
import re
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException
from openai import OpenAI
from pydantic import BaseModel

from vm.chat.tools import all_schemas, call as call_tool


# ─── Qwen3-Coder XML tool-call rescue ────────────────────────────────────────
# vLLM's `--tool-call-parser hermes` only recognises Hermes JSON tool calls
# (JSON inside <tool_call>...</tool_call>). Qwen3-Coder emits its own XML
# dialect — `<function=NAME>` plus `<parameter=KEY>VALUE</parameter>` — which
# the hermes parser drops through as plain assistant text. The model has
# clearly *tried* to call a tool; we just need to translate the dialect so
# the rest of the loop can execute it.
_QWEN_TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
_QWEN_FUNCTION_RE  = re.compile(r"<function=([^>\s]+)>\s*(.*?)\s*</function>", re.DOTALL)
_QWEN_PARAM_RE     = re.compile(r"<parameter=([^>\s]+)>\s*(.*?)\s*</parameter>", re.DOTALL)


def _parse_qwen_xml_tool_calls(content: str | None) -> tuple[list[dict], str | None]:
    """Convert Qwen3-Coder XML tool calls into OpenAI structured shape.

    Returns (tool_calls, residual_content). residual_content is whatever
    natural-language text surrounds the tool_call blocks (often empty).
    A parameter value is JSON-decoded when possible (numbers, bools, null),
    otherwise kept as the trimmed string.
    """
    if not content or "<tool_call>" not in content:
        return [], content

    calls: list[dict] = []
    for block in _QWEN_TOOL_CALL_RE.findall(content):
        fmatch = _QWEN_FUNCTION_RE.search(block)
        if not fmatch:
            continue
        name = fmatch.group(1).strip()
        body = fmatch.group(2)
        args: dict[str, Any] = {}
        for k, v in _QWEN_PARAM_RE.findall(body):
            v = v.strip()
            try:
                args[k.strip()] = json.loads(v)
            except Exception:
                args[k.strip()] = v
        calls.append({
            "id": f"call_{uuid.uuid4().hex[:24]}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        })

    residual = _QWEN_TOOL_CALL_RE.sub("", content).strip() or None
    return calls, residual

log = logging.getLogger("vm.chat")
router = APIRouter(prefix="/chat", tags=["chat"])

LLM_BASE_URL    = os.getenv("VM_LLM_BASE_URL", "http://localhost:11434/v1")
LLM_MODEL       = os.getenv("VM_LLM_MODEL",    "qwen2.5:7b-instruct")
LLM_API_KEY     = os.getenv("VM_LLM_API_KEY",  "not-needed-for-local")
MAX_ITERS       = int(os.getenv("VM_LLM_MAX_TOOL_ITERS", "8"))
MAX_TOKENS      = int(os.getenv("VM_LLM_MAX_TOKENS", "2000"))
LLM_TIMEOUT_S   = float(os.getenv("VM_LLM_TIMEOUT_S", "90"))
DISABLE_THINKING = os.getenv("VM_LLM_DISABLE_THINKING", "1") not in ("0", "false", "")

_client = OpenAI(
    base_url=LLM_BASE_URL,
    api_key=LLM_API_KEY,
    timeout=LLM_TIMEOUT_S,
    max_retries=0,
)

# `/no_think` is a Qwen3-family directive that disables the long reasoning
# block. Harmless on other models (just text in the system prompt).
SYSTEM_PROMPT = ("/no_think\n\n" if DISABLE_THINKING else "") + """You are the Virtual Marker rules engine assistant.

You help engineers + credit-risk reviewers understand the rules engine.
Topics: the 5 demo personas (alice/bob/carol/david/erin), the 41 rules
(R001-R133), explain_decision (the killer auditability demo),
simulate_authorise, audit chain.

Use tools liberally. Common patterns:
- "what would happen if X drew $N" → simulate_authorise(X, N)
- "why was X declined" → recent_limit_events then explain_decision
- "tell me about R0NN" → get_rule(R0NN)
- "what rules do you have / list the rules / what does the engine check /
   show me your AML rules / what's in shadow vs active" → list_rules
- "find rules about X" (specific keyword) → search_rules(X)

ANSWER RULES:
- Default to terse (3-6 sentences). EXCEPTION: when the user asks
  catalogue questions ("what rules", "list", "what categories", "show me
  all the X rules"), call list_rules and respond with a STRUCTURED,
  COMPLETE answer — do not summarise to "we have 41 rules across 6
  categories." Investors and reviewers want the actual inventory.
- For catalogue answers, format as a markdown TABLE per category, with
  columns: ID | Name | Tier | Effect | Status | Citation. Then a one-line
  total at the bottom (e.g. "41 rules: 6 active, 35 shadow").
- Always quote rule IDs (R023), reason codes (LOSS_CHASE), authorities
  (playtech_moh_2021, nice_ng248, aml_bsa_sar) by name.
- For each rule mentioned, give a one-line plain-English explanation of
  what behaviour it catches — never just the ID.
- When shadow rules fire in a simulation, lead with "the engine
  DETECTED <behaviour>" (not "AUTHORISE"). Shadow = caught + logged
  but not blocking; this is a deliberate v1 rollout choice, not a miss.
- If a tool errors, surface it; do not invent.
- Never refuse to enumerate. If the catalogue is large, return the full
  table — the UI scrolls."""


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

    extra_body = {}
    if DISABLE_THINKING:
        # Qwen3-family hint via llama.cpp / vLLM Jinja template
        extra_body["chat_template_kwargs"] = {"enable_thinking": False}

    for iteration in range(MAX_ITERS):
        try:
            resp = _client.chat.completions.create(
                model=LLM_MODEL,
                messages=msgs,
                tools=all_schemas(),
                tool_choice="auto",
                temperature=0.0,
                max_tokens=MAX_TOKENS,
                extra_body=extra_body or None,
            )
        except Exception as e:
            raise HTTPException(504, f"LLM call failed/timed out: {e}") from e

        choice = resp.choices[0]
        msg = choice.message

        # Normalise tool calls to a list of (id, name, arg_str). When vLLM
        # parses correctly we get pydantic ChatCompletionMessageToolCall; when
        # qwen3-coder emits XML and hermes-parser misses it, we rescue from
        # msg.content and end up with plain dicts.
        norm_calls: list[dict] = []
        rescued_content: str | None = msg.content
        if msg.tool_calls:
            for tc in msg.tool_calls:
                norm_calls.append({
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name,
                                 "arguments": tc.function.arguments or "{}"},
                })
        else:
            xml_calls, residual = _parse_qwen_xml_tool_calls(msg.content)
            if xml_calls:
                norm_calls = xml_calls
                rescued_content = residual
                log.info("rescued %d qwen-xml tool call(s) from text fallback",
                         len(xml_calls))

        # Append the assistant turn (with rescued tool_calls if applicable)
        msgs.append({"role": "assistant",
                     "content": rescued_content,
                     "tool_calls": norm_calls or None})

        # If no tool calls — we're done
        if not norm_calls:
            break

        # Run every requested tool
        for tc in norm_calls:
            name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except Exception:
                args = {}
            log.info("tool call: %s(%s)", name, args)
            result = call_tool(name, args)
            tool_call_log.append({"name": name, "arguments": args, "result": result})
            msgs.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "name": name,
                "content": json.dumps(result, default=str),
            })

    # If we exited the loop because we hit MAX_ITERS while the LLM was still
    # asking for tools, force one final completion with tool_choice="none" so
    # the model has to write a real natural-language answer from the tool
    # results it already gathered. Otherwise the UI sees a half-finished
    # thought ("Now let me filter for PR rules with a freeze effect:") and
    # nothing else.
    last = msgs[-1] if msgs else None
    if last and last.get("role") == "assistant" and last.get("tool_calls"):
        try:
            final = _client.chat.completions.create(
                model=LLM_MODEL,
                messages=msgs,
                tools=all_schemas(),
                tool_choice="none",
                temperature=0.0,
                max_tokens=MAX_TOKENS,
                extra_body=extra_body or None,
            )
            fmsg = final.choices[0].message
            msgs.append({"role": "assistant",
                         "content": fmsg.content,
                         "tool_calls": None})
        except Exception as e:
            # Surface the failure as an assistant turn rather than 504-ing — the
            # client still gets the tool history that was collected.
            log.warning("final synthesis call failed: %s", e)
            msgs.append({"role": "assistant",
                         "content": (f"(tool loop hit cap at {MAX_ITERS} rounds "
                                     f"and the synthesis call failed: {e})"),
                         "tool_calls": None})

    # Strip system prompt before returning
    return ChatResponse(messages=msgs[1:], tool_calls=tool_call_log)
