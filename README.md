# Virtual Marker™ — Responsible Technology

Data architecture for **Virtual Marker™**, a portable, real-time
credit-controlled digital wallet for the US online gaming industry.

US Patent **12,573,261 B2** (Mar 10, 2026 — inventors Brook Negussie &
Ralph J. Ianuzzi Jr., RT Capital Partners). This repo is the data
architect's working artefact set: spec mapping, ontology, rules engine,
agent design, and decision log.

## Layout

```
docs/
  architecture.md                 — RT-specific i2c+Postgres deployment (v0.2)
  ontology-driven-architecture.md — portable platform layer (v0.1)
  agent-flow.md                   — LangGraph Tier-3 design (v0.1)
  ontology-creation-process.md    — concept + rule authoring workflow (v0.1)
  rules-engine-architecture.md    — comprehensive rules engine spec (v0.1, 17 sections)
  decisions.md                    — ADR log (currently 12 ADRs; ADR-013 + 014 pending)
  diagrams/                       — 8 Mermaid diagrams (.mmd + rendered .png/.svg)

ontology/
  README.md                       — authoring + CI workflow
  rules/                          — 36 :Rule YAMLs (Tier 1 + Tier 2, status=shadow)
  reason-codes/                   — 41 :ReasonCode YAMLs (ECOA Reg B notice-grade)
  references/                     — 9 :Reference YAMLs (Playtech, NICE, GLI-19, …)
  spec-requirements/              — 78 :SpecRequirement YAMLs (PDF spec mirror)
  _seed_v1_rules_engine.py        — idempotent seeder for rules + codes + refs
  _seed_spec_requirements.py      — idempotent seeder for spec mirror

rules-engine.json                 — exported live state from FalkorDB (60 KB)
```

## Read this first

1. `docs/rules-engine-architecture.md` — the comprehensive spec
2. `docs/decisions.md` — what we settled and why
3. `rules-engine.json` — the live rule library at a glance

## Storage

- **FalkorDB** — definitions (`:Rule`, `:Concept`, `:ReasonCode`, `:Reference`, `:SpecRequirement`)
- **Postgres** — state + history (facility, drawdown, limit_event, ledger)
- **DragonflyDB** — derived hot-path cache (compiled rules, online features)

## Status

- **Rules engine** — 41 rules seeded (Tier 1: 5 hard limits, Tier 2: 36 declarative). All in `shadow` status; promotion to `active` gated on backtest.
- **Spec coverage** — 78 `:SpecRequirement` nodes mirroring all of §2 + §3 + §5.2 + §6 + §7 + §8 + §9 of the data architecture specification.
- **Ontology gap** — 16 of 29 spec tables not yet mapped to `:Concept` (D2 Wallet, D5 Activity, D6 RG, D7 Compliance subset). Pending ADR.

## Provenance — every threshold cites an authority

| Authority | Rules |
|---|---|
| Playtech BetBuddy *Behavioural Markers of Harm* (2021) | 19 |
| NICE Guideline NG248 (Jan 2025) | 6 |
| GLI-19 Interactive Gaming Systems v3.0 | 4 |
| FinCEN BSA/AML SAR | 4 |
| UKGC affordability guidance (2022) | 3 |
| Operator policy (RT default + per-operator overrides) | 3 |
| NJDGE technical standards | 2 |
| CEN/TC 456 (in development) | reserved |
| ECOA Reg B (12 CFR §1002) | governs all reason-code descriptions |

Every rule's `cites` edge resolves to a `:Reference` node carrying the
authority's title, publisher, URL, and summary. Auditability is one
Cypher query.
