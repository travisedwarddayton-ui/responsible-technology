# Virtual Marker™ — Agent Layer Design (Tier 3)

**Status:** Draft v0.1 · 2026-04-27 · **see ADR-014 GraphRAG note below**
**Phase:** 2 (deferred from v1 per architecture.md §6, §10)
**Framework:** LangGraph
**Companion:** `architecture.md` v0.2 (especially §6 Decision Function)
**Diagrams:** `docs/diagrams/` — see especially `01-three-layer-stack` (where agents sit in the stack), `02-control-loop` (Tier 3 in context), `07-langgraph-agent-flow` (canonical Limit-Tuning Agent), `08-rules-in-graph` (the substrate agents read).

> **Update 2026-04-27 (ADR-014 — GraphRAG):** Tier-3 agent reasoning is
> **GraphRAG over the unified rule+ontology graph in FalkorDB**, not raw
> typed-tool calls into Postgres. The agent's "context-gathering" stage
> (see §2 step 1) is now: traverse the FalkorDB graph from the
> person_id, retrieve the relevant subgraph (this person's facility +
> applicable `:Rule` nodes via READS edges + recent events + welfare
> signals + prior LimitEvents), then reason over that structured
> context. The MCP-style read tools described in §4 still exist but are
> implemented as graph queries underneath.
>
> **What this enables operationally:** an agent can ask *"which rules
> currently apply to this person, what do they read, and what would
> they mutate?"* and get a structured answer by graph traversal. The
> Limit-Tuning Agent's "synthesise a proposal" step can include
> *"propose a new rule with these READS/MUTATES edges"* as one possible
> output — turning the agent into a co-author of the rule library, not
> just a one-off decisioner. (Phase 2b+ work.)

---

## 1. Why LangGraph (and not raw LLM calls)

The Tier-3 agent layer exists to handle decisions that fall *between*
deterministic Tier-1 hard limits and declarative Tier-2 rules — cases
where a free-text rationale and a chain of evaluators is more useful than
a single `reason_code`. The shape of that work is:

- **Multi-step**: gather context → evaluate from multiple angles → synthesise
  → route → commit
- **Stateful**: each step accumulates into a shared state object the next
  step reads from
- **Branching**: outputs of one step decide whether to escalate to a human,
  commit autonomously, or short-circuit
- **Tool-using**: every step reads from or writes to the VM data plane via
  a small set of typed tools
- **Human-in-the-loop**: regulated decisions above a threshold pause for
  underwriter sign-off
- **Auditable**: every step's reasoning has to be inspectable later

LangGraph natively supports all of this:
- `StateGraph[T]` for the typed state container
- Conditional edges for branching
- Tool nodes with structured I/O
- `interrupt_before` / `interrupt_after` for human-in-the-loop
- Checkpointer (Postgres-backed) that persists the full state at every
  step — **this is our agent-reasoning audit trail, for free**

What we get over raw LLM-with-tool-calls: the graph is *the contract*. A
regulator can be shown the StateGraph diagram and the checkpoint table and
get a complete picture of how an agent decision was reached. With a raw
ReAct loop, the contract is buried in prompt strings and unstructured
trajectories.

---

## 2. The Canonical Flow — Limit-Tuning Agent

This is the agent that runs in Tier 3 of the decision function. Triggered
by:
- An underwriter manually flagging a case for agent evaluation
- A Tier-2 rule firing with `requires_review=true` (e.g., a borderline
  velocity case that the rule wants a second opinion on)
- A scheduled batch sweep over active facilities (run by the Risk-Triage
  Agent — see §6)
- A customer-initiated limit-increase request

```
                    ┌─────────────────┐
                    │     ENTRY       │
                    │  trigger:       │
                    │  - rule flag    │
                    │  - underwriter  │
                    │  - batch sweep  │
                    │  - customer req │
                    └────────┬────────┘
                             │
                             ▼
                    ┌─────────────────┐
                    │ CONTEXT         │
                    │ GATHERER        │  tools:
                    │                 │  ▸ get_facility(person_id)
                    │ Pulls full      │  ▸ get_features_all(person_id)
                    │ snapshot:       │  ▸ get_recent_drawdowns(p, 30d)
                    │ - facility      │  ▸ get_limit_events(p, 90d)
                    │ - features      │  ▸ get_responsible_signals(p)
                    │ - history       │  ▸ get_kyc_record(p)
                    │ - prior actions │
                    └────────┬────────┘
                             │
              ┌──────────────┴──────────────┐
              │  parallel evaluators        │
              ▼                             ▼
    ┌───────────────────┐         ┌───────────────────┐
    │ AFFORDABILITY     │         │ HARM-PATTERN      │
    │ EVALUATOR (LLM)   │         │ EVALUATOR (LLM)   │
    │                   │         │                   │
    │ Inputs:           │         │ Inputs:           │
    │  - declared_income│         │  - velocity windows│
    │  - utilisation    │         │  - late_night_pct │
    │  - outstanding    │         │  - loss_chasing   │
    │  - repayment hist │         │  - stake escalat. │
    │                   │         │  - operator concn │
    │ Output:           │         │ Output:           │
    │  - verdict        │         │  - patterns_found │
    │    (ok/strain/    │         │  - severity       │
    │     breach)       │         │  - reasoning      │
    │  - reasoning      │         │                   │
    └─────────┬─────────┘         └─────────┬─────────┘
              │                             │
              └──────────────┬──────────────┘
                             │
                             ▼
                    ┌─────────────────┐
                    │ POLICY-FIT      │
                    │ EVALUATOR (LLM) │
                    │                 │
                    │ Reads jurisdic- │
                    │ tion bundle +   │
                    │ both verdicts;  │
                    │ flags any       │
                    │ regulatory      │
                    │ concern (e.g.   │
                    │ NJDGE limit)    │
                    └────────┬────────┘
                             │
                             ▼
                    ┌─────────────────┐
                    │ PROPOSAL        │
                    │ SYNTHESIZER     │  tools:
                    │ (LLM)           │  ▸ draft_limit_event(...)
                    │                 │
                    │ Combines all    │
                    │ three evaluators│
                    │ → proposes      │
                    │ delta + reason_ │
                    │ code + narrative│
                    └────────┬────────┘
                             │
                             ▼
                    ┌─────────────────┐
                    │ ROUTER          │
                    │                 │
                    │ if |delta| >    │
                    │ threshold OR    │
                    │ policy concern  │
                    │ raised          │
                    │   → HUMAN       │
                    │ else            │
                    │   → COMMIT      │
                    └──┬───────────┬──┘
                       │           │
                       ▼           ▼
              ┌──────────────┐  ┌──────────────────┐
              │ HUMAN        │  │ COMMIT           │  tools:
              │ SIGNOFF      │  │ (autonomous)     │  ▸ write_limit_event(
              │ (interrupt)  │  │                  │     trigger_source=
              │              │  │ Direct write     │     'llm_agent',
              │ Underwriter  │  │ to credit.       │     actor_id=<uuid>,
              │ approves /   │  │ limit_event      │     reason_code=...,
              │ rejects /    │  │ + audit          │     reason_narrative=)
              │ overrides    │  │                  │  ▸ update_facility(
              │ via admin UI │  │                  │     current_limit=...)
              └──────┬───────┘  └────────┬─────────┘
                     │                   │
                     ▼                   │
              ┌──────────────┐           │
              │ COMMIT       │           │
              │ (with        │           │
              │ underwriter  │           │
              │ actor_id +   │           │
              │ trigger_src= │           │
              │ 'manual_     │           │
              │  underwriter'│           │
              │  + agent_rec │           │
              │  ID in       │           │
              │  narrative)  │           │
              └──────┬───────┘           │
                     │                   │
                     └─────────┬─────────┘
                               │
                               ▼
                    ┌─────────────────┐
                    │ POST-COMMIT     │
                    │ - emit event to │
                    │   outbox        │
                    │ - update feat.  │
                    │   store         │
                    │ - notify operat.│
                    │   if facility   │
                    │   frozen        │
                    └─────────────────┘
```

**Key audit-trail discipline:** the LangGraph checkpoint (full state at
every node, persisted in Postgres) is referenced by `agent_run_id` in
`credit.limit_event.reason_narrative`. A regulator asking "show me the
agent's reasoning for the limit change on X" gets the checkpoint trail,
which contains every intermediate verdict from every evaluator, the
features that were read, and the synthesiser's prompt + response.

---

## 3. State Schema

```python
from typing import TypedDict, Literal
from datetime import datetime
from decimal import Decimal

class LimitTuningState(TypedDict):
    # Inputs
    person_id: str
    trigger_source: Literal[
        "rule_flag", "underwriter_request", "batch_sweep", "customer_request"
    ]
    trigger_context: dict  # rule_id if rule_flag, etc.

    # Gathered context
    facility: dict          # credit.facility row
    features: dict          # full feature vector
    recent_drawdowns: list  # last 30d
    limit_event_history: list  # last 90d
    responsible_signals: list  # active welfare signals
    kyc_record: dict

    # Evaluator outputs
    affordability_verdict: Literal["ok", "strain", "breach"] | None
    affordability_reasoning: str | None
    harm_patterns_found: list[str]
    harm_severity: Literal["none", "low", "med", "high"] | None
    harm_reasoning: str | None
    policy_concerns: list[str]

    # Synthesised proposal
    proposed_delta: Decimal | None
    proposed_new_limit: Decimal | None
    proposed_reason_code: str | None
    proposed_narrative: str | None

    # Routing + commit
    requires_human_signoff: bool
    underwriter_decision: Literal["approve", "reject", "override"] | None
    underwriter_id: str | None
    underwriter_override_value: Decimal | None
    final_limit_event_id: str | None
    agent_run_id: str  # checkpoint key
```

---

## 4. Tools (MCP-style)

The agents read and write through a small, typed tool surface. Same
tools the underwriter admin UI calls — single source of truth.

### Read tools (no side effects)
- `get_facility(person_id) -> Facility`
- `get_features_all(person_id) -> dict[feature_name, value]`
- `get_features_named(person_id, names: list[str]) -> dict`
- `get_recent_drawdowns(person_id, window: timedelta) -> list[Drawdown]`
- `get_limit_events(person_id, window: timedelta) -> list[LimitEvent]`
- `get_responsible_signals(person_id) -> list[Signal]`
- `get_kyc_record(person_id) -> KycRecord`
- `get_jurisdiction_policy(jurisdiction_code) -> PolicyBundle`

### Write tools (audited, idempotent)
- `draft_limit_event(...) -> DraftId` — creates a *draft* limit_event for
  human review; never mutates `credit.facility.current_limit`
- `write_limit_event(...) -> LimitEventId` — commits a limit_event AND
  updates `credit.facility.current_limit`. Requires `trigger_source` and
  `actor_id`.
- `freeze_facility(person_id, reason) -> LimitEventId` — sets
  `credit.facility.status = 'frozen'` (Tier-1 effect)
- `notify_operator(operator_id, event) -> bool` — push notification of
  facility status change

### Human-in-the-loop tools
- `request_underwriter_review(state) -> InterruptHandle` — pauses graph
  execution, surfaces the case in the underwriter queue, resumes when
  underwriter responds via the admin UI

---

## 5. LangGraph Skeleton (Python, ~50 lines)

```python
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import interrupt

def build_limit_tuning_graph():
    g = StateGraph(LimitTuningState)

    g.add_node("gather_context", gather_context_node)
    g.add_node("eval_affordability", eval_affordability_node)
    g.add_node("eval_harm", eval_harm_node)
    g.add_node("eval_policy", eval_policy_node)
    g.add_node("synthesize", synthesize_proposal_node)
    g.add_node("human_signoff", human_signoff_node)  # uses interrupt()
    g.add_node("commit_autonomous", commit_autonomous_node)
    g.add_node("commit_with_underwriter", commit_with_underwriter_node)
    g.add_node("post_commit", post_commit_node)

    g.add_edge(START, "gather_context")

    # Parallel evaluators
    g.add_edge("gather_context", "eval_affordability")
    g.add_edge("gather_context", "eval_harm")
    g.add_edge(["eval_affordability", "eval_harm"], "eval_policy")
    g.add_edge("eval_policy", "synthesize")

    # Conditional routing
    def route_after_synthesis(state: LimitTuningState):
        delta = abs(state["proposed_delta"] or 0)
        threshold = state["facility"]["origination_limit"] * Decimal("0.25")
        needs_human = delta > threshold or state["policy_concerns"]
        return "human_signoff" if needs_human else "commit_autonomous"

    g.add_conditional_edges(
        "synthesize", route_after_synthesis,
        {"human_signoff": "human_signoff",
         "commit_autonomous": "commit_autonomous"},
    )

    g.add_edge("human_signoff", "commit_with_underwriter")
    g.add_edge("commit_autonomous", "post_commit")
    g.add_edge("commit_with_underwriter", "post_commit")
    g.add_edge("post_commit", END)

    checkpointer = PostgresSaver.from_conn_string(POSTGRES_URL)
    return g.compile(checkpointer=checkpointer)
```

The `interrupt()` inside `human_signoff_node` is the LangGraph primitive
that pauses execution and persists state. The underwriter admin UI
resumes the graph via `graph.invoke(None, config=resume_config)` after
the underwriter clicks approve/reject/override.

---

## 6. The Other Agents (sketched)

All reuse the same pattern: typed state → gather context → parallel
evaluators → synthesise → route → human or autonomous commit → audit.
Differences are in tools and evaluator nodes.

### 6.1 Onboarding-Underwriter Agent
- **Trigger:** new KYC `verified` event from i2c
- **Goal:** propose initial credit limit + facility terms
- **Evaluators:** affordability (declared income vs. national medians),
  jurisdiction-fit, fraud-risk-context (read from i2c side via
  i2c-fraud-context tool)
- **Default routing:** *all* origination decisions require human signoff
  in v2; agent's role is to draft a defensible proposal, not commit
- **Output:** `credit.facility.opened` event with origination_limit set

### 6.2 Risk-Triage Agent
- **Trigger:** scheduled (every 6h) sweep over `credit.facility` where
  `status = 'active'` and `last_reviewed_at < now - 7d`
- **Goal:** identify emerging risk patterns, propose preemptive limit
  changes
- **Evaluators:** velocity-trend, escalation-trend, late-pattern-trend
- **Routing:** any proposed change > 25% goes to human; below threshold
  the agent commits and writes the limit_event; flat (no change) commits
  a `last_reviewed_at` update
- **This is where the agent layer earns its keep at scale** — sweeping
  10K+ facilities is impractical for human underwriters

### 6.3 Compliance-Audit Agent
- **Trigger:** regulator inquiry (manual trigger from compliance team)
- **Goal:** assemble narrative explanation of every decision affecting a
  given person_id over a date range
- **Tools:** read-only over limit_events, drawdowns, features, signals
- **Output:** structured PDF / structured-JSON regulator response with
  every reason_code aggregated, every limit change explained, every
  agent run referenced by checkpoint
- **No human-in-the-loop required** in the graph — but the compliance
  officer reviews the assembled output before sending to regulator

### 6.4 DSR Agent (CCPA / future GDPR)
- **Trigger:** customer-submitted DSR via privacy portal
- **Goal:** assemble export (right-to-know) or execute crypto-shred
  (right-to-delete)
- **Hard requirement:** human approval before any deletion (LangGraph
  `interrupt`)
- **Output:** export ZIP or `dsr.executed` event

### 6.5 Operator-Onboarding Agent
- **Trigger:** new operator application
- **Goal:** evaluate operator KYB, jurisdictional fit, integration
  readiness, draft platform.operator + integration plan
- **Output:** approval recommendation; commercial team commits

---

## 7. Audit-Trail Integration

The non-negotiable: every agent decision lands in
`credit.limit_event` with the same shape as a rules-engine decision.

Schema additions (extension to spec):

```sql
ALTER TYPE trigger_source ADD VALUE 'llm_agent';
ALTER TYPE trigger_source ADD VALUE 'risk_triage_agent';

ALTER TABLE credit.limit_event
  ADD COLUMN agent_run_id TEXT NULL;  -- LangGraph checkpoint thread_id

CREATE INDEX limit_event_agent_run_idx
  ON credit.limit_event(agent_run_id) WHERE agent_run_id IS NOT NULL;

CREATE TABLE agent.run (
  agent_run_id TEXT PRIMARY KEY,        -- LangGraph thread_id
  agent_name TEXT NOT NULL,             -- e.g. 'limit_tuning'
  agent_version TEXT NOT NULL,          -- semver of graph definition
  person_id UUID NOT NULL,
  trigger_source TEXT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL,
  completed_at TIMESTAMPTZ,
  outcome TEXT,                          -- 'committed', 'rejected_by_human', 'errored'
  final_limit_event_id UUID NULL REFERENCES credit.limit_event(event_id),
  -- LangGraph checkpoint data lives in its own tables (per PostgresSaver schema)
  -- This table is the regulator-friendly index/summary
  CONSTRAINT fk_limit_event FOREIGN KEY (final_limit_event_id)
    REFERENCES credit.limit_event(event_id)
);
```

A regulator asking "show me the agent's reasoning for limit_event X" gets:
1. `credit.limit_event` row → `agent_run_id`
2. `agent.run` row → `agent_name`, `agent_version`, `started_at`
3. LangGraph checkpoint table → full state at every node, including
   evaluator verdicts, feature values read, prompt + completion at every
   LLM call

---

## 8. Model Choice

### Phase 2 (prototype)
**Local Qwen3.6-27B** via the existing `workbench` stack. Travis's
local-only preference rules out cloud-hosted models for prototyping.
Qwen3.6 is good enough for evaluator nodes (verdict + reasoning over
small structured inputs) and the synthesiser node.

### Phase 3 (production)
Re-evaluate after ~100 real agent runs:
- Quality: do the evaluators produce verdicts a human underwriter agrees
  with > 85% of the time?
- Latency: can Qwen3.6 hit a 30s end-to-end SLA for a full graph run?
- Cost / hosting: local inference at Phase-3 traffic load may need
  dedicated GPU capacity

If Qwen3.6 underperforms, the candidate replacements (in order of
local-friendliness): Llama-3.5-70B-Instruct local, then Anthropic Claude
Haiku (cheap + fast, but cloud — would need Travis's sign-off), then
Claude Sonnet for the synthesiser only.

The graph topology is model-agnostic. Swapping a model is a node-level
config change, not an architectural change.

---

## 9. Phase Sequencing (relative to architecture.md §10)

This Tier-3 layer is **Phase 2** in the broader plan. Within Phase 2:

| Sub-phase | Scope | Duration |
|-----------|-------|----------|
| 2a | Limit-Tuning Agent only, autonomous mode disabled (always human signoff). Validates the pattern, builds the underwriter trust. | 4 weeks |
| 2b | Risk-Triage Agent (autonomous below threshold). The first agent that scales. | 3 weeks |
| 2c | Onboarding-Underwriter Agent (always human signoff for v2). | 3 weeks |
| 2d | Compliance-Audit Agent + DSR Agent. | 4 weeks |
| 2e | Operator-Onboarding Agent. | 2 weeks |

**Phase 2a starts only after Phase 1 has accumulated ~100 manually-
underwritten decisions** — those become the few-shot examples and the
quality bar for the first evaluator. Trying to ship agents without that
ground truth is what produces the agentic-failure stories.

---

## 10. What This Document Is Not

- It is not a prompt library. The actual evaluator prompts get developed
  iteratively against real cases in Phase 2a.
- It does not pick the underwriter-signoff threshold (currently sketched
  as 25% of origination_limit). Real number comes from Phase 1 manual
  decisions.
- It does not specify the agent-failure mode (model unavailable, tool
  call timeout, infinite loop). LangGraph has standard patterns; details
  in the implementation runbook.
- It does not commit to local-only forever. The model choice is
  re-evaluated at end of Phase 2.
