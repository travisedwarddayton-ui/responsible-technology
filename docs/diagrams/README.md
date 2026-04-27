# Diagrams — Virtual Marker™

Four diagrams that together describe the architecture. Each is committed
as **Mermaid source** (`.mmd`, editable, version-controllable) plus
**rendered PNG** (drop into a slide deck) and **rendered SVG** (vector,
scales without loss for print or zoom).

| File | Purpose | Audience |
|---|---|---|
| `01-three-layer-stack` | The strategic view: Agents → Ontology → Adapters → Customer DBs. Shows that RT's deployment is one of N possible. | RT principals, prospective customers, investors |
| `02-control-loop` | The operational view: regulator pattern (sensors → decision → actuator + audit). | Engineers, regulators, the team |
| `03-ontology-graph` | The data model: 11 ontology concepts and their typed edges. | Engineers, anyone designing rules or agents |
| `04-hot-path-sequence` | The runtime view: end-to-end authorization decisioning sequence (operator → i2c → VM → back). | Engineers, integration partners, regulators |
| `05-data-flow` | Comprehensive data flow showing all 8 storage products + arrows annotated with payload types. **Very detailed — open at full resolution (~10K×8K) and zoom.** | Engineers needing the whole picture in one view |
| `06-storage-inventory` | Pure storage-per-product reference: each database with its tables / keys / node-labels and column datatypes. **Read this when you need to know "where does X live and what's its type?"** | Engineers writing DDL, integration partners, auditors |
| `07-langgraph-agent-flow` | The Tier-3 LangGraph StateGraph for the canonical Limit-Tuning Agent: gather context → parallel evaluators → synthesise → router → human-signoff *or* autonomous-commit → post-commit. Dashed `checkpoint` lines from every stage make the audit-trail-by-construction visible. | Engineers building the agent layer (Phase 2), auditors |
| `08-rules-in-graph` | **ADR-014 strategic pivot.** Shows the rules-in-FalkorDB pattern: an example `:Rule` subgraph (with READS/MUTATES/CARRIES/GOVERNED_BY edges), the compile→cache→evaluate hot path, the explainability backward traversal (LimitEvent → Rule → Feature → ReasonCode), and the Tier-3 agent GraphRAG flow. The diagram that explains *why explainability works mechanically*. | RT principals, regulators, engineers, anyone making the explainability case |
| `09-agent-traversal` | **Investor hero diagram.** Single-frame story: request → Decision Service (Tier 2 evaluator + Tier 3 LangGraph agent) → FalkorDB rule graph (41 rules · 41 reason codes · 9 references · 11 concepts) → decision + audit + adverse-action notice. Shows the forward path (decide) and backward path (explain) using the same graph. | Investors, RT principals, prospective customers |
| `10-rule-subgraph-zoom` | **One rule fully resolved.** Concrete zoom on `:Rule R023 deposit_post_loss_chase` showing all five edges resolving: READS the feature, MUTATES the facility, CARRIES the LOSS_CHASE reason code, CITES the Playtech 2021 research, GOVERNED_BY US-NJ. Use after `09` to make the abstract concrete. | Investors, regulators, anyone asking "show me one example end-to-end" |

## How to view

- **In a markdown viewer / GitHub:** open the `.mmd` file — Mermaid is
  rendered natively.
- **In a browser, no install:** paste the `.mmd` content into
  <https://mermaid.live> for live editing.
- **In a slide deck or PDF:** use the `.png` (high-res, 1920×1280@2x) or
  the `.svg` (vector — best for print).
- **In VS Code:** install the *Mermaid Preview* extension; live preview
  of any `.mmd`.

## How to edit

The `.mmd` files are the source of truth. Edit them, then regenerate the
PNG/SVG (see below). Do **not** edit PNG/SVG directly — they get
overwritten on the next render.

## How to regenerate the rendered images

Requires Docker. The official `minlag/mermaid-cli` image bundles Chromium
and works without any host dependencies.

```bash
cd docs/diagrams
for f in *.mmd; do
  base="${f%.mmd}"
  # PNG (high-res, 2× scale)
  docker run --rm -u "$(id -u):$(id -g)" -v "$PWD:/data" minlag/mermaid-cli \
    -i "/data/$f" -o "/data/${base}.png" \
    -c /data/mermaid.json -w 1920 -H 1280 -s 2 -b white
  # SVG (vector)
  docker run --rm -u "$(id -u):$(id -g)" -v "$PWD:/data" minlag/mermaid-cli \
    -i "/data/$f" -o "/data/${base}.svg" \
    -c /data/mermaid.json -b white
done
```

The `mermaid.json` config in this directory pins font + theme + flowchart
options so renders are consistent across machines.

## Conventions used in the diagrams

**Colour:**
- 🟡 Yellow / amber — anchors, identity, the regulated subject
- 🔵 Blue — agents, money/credit, decision tiers
- 🟣 Purple — ontology, decisioning, agent layer (Tier 3)
- 🔴 Red — audit, append-only history, Phase-1 path / current scope
- 🟢 Green — surface (operators, bindings, actuator)
- 🟠 Orange / amber — welfare, embedding services
- ⚫ Slate — policy, jurisdictional, customer substrates

**Edge style:**
- Solid → live in v1 / Phase 1
- Dashed → deferred to Phase 2+ or future customer

**Sizing:** PNG renders are 1920×1280 at 2× scale (effectively 3840×2560)
which is high-res enough for any slide deck or print.

## Provenance

These diagrams are derived from the architectural docs:
- `architecture.md` v0.2 (RT-specific i2c+Postgres deployment)
- `agent-flow.md` v0.1 (LangGraph Tier-3)
- `ontology-driven-architecture.md` v0.1 (portable platform layer)
- `decisions.md` (the decision log)

If you change those docs in a way that affects the architecture, also
update the relevant `.mmd` files and re-render.
