# Virtual Marker™ — Rules Engine Architecture

**Version:** v0.1 · 2026-04-27
**Status:** Draft for ratification
**Anchored on:** Spec §2 (Domain Model) + §3.3 (Credit Engine Domain), ADR-013 (YAML source-of-truth), ADR-014 (rules-in-FalkorDB)

---

## 0. Purpose & relationship to other docs

This document specifies the rules engine that powers the Virtual Marker™
"Credit Engine" domain (spec §3.3). It is the operational completion of
ADR-014. Read it alongside:

- `architecture.md` v0.2 — RT-specific i2c+Postgres deployment
- `ontology-driven-architecture.md` v0.1 — portable platform layer
- `agent-flow.md` v0.1 — LangGraph Tier-3 design
- `ontology-creation-process.md` v0.1 — ontology + rule authoring workflow
- `decisions.md` — ADR log

It supersedes the v0 spec's `credit.rule` table (which placed rules in
Postgres jsonb). Per ADR-014, rules now live in FalkorDB as `:Rule`
nodes; the `rule_id` foreign key on `credit.limit_event` points at
`:Rule.id` in FalkorDB rather than a Postgres row.

---

## 1. The boundary: FalkorDB / Postgres / DragonflyDB

The Credit Engine domain spans three storage tiers. Each tier is the
**source of truth for exactly one kind of thing**; nothing is duplicated.

| Concern | Store | Rationale |
|---|---|---|
| **Definitions** — `:Rule`, `:Concept`, `:ReasonCode`, `:Jurisdiction`, the edges between them | **FalkorDB** | Graph-native traversal; agents do GraphRAG; explainability is a backward Cypher walk; thresholds are node properties |
| **State** — `credit.facility`, `wallet.account`, `wallet.ledger_entry` | **Postgres** | ACID under concurrent drawdowns; double-entry consistency; per-person KMS column encryption for crypto-shred |
| **History** — `credit.limit_event`, `credit.drawdown`, `wallet.ledger_entry` | **Postgres (append-only)** | Regulator-queryable in SQL; partitioning + columnar archive at scale; immutability via grant, not application logic |
| **Hot-path cache** — compiled rule artifacts; online feature snapshots | **DragonflyDB** | Sub-millisecond reads; refresh-on-event; volatile (rebuilt from FalkorDB + Postgres on cold-start) |

The clean rule:

> **FalkorDB = definitions. Postgres = state + history. DragonflyDB = derived hot-path cache.**

---

## 2. The graph schema

### 2.1 Node types

| Label | Purpose | Cardinality |
|---|---|---|
| `:Rule` | Decision logic — IF condition THEN effect | ~30 in v1, ~150 by v2 |
| `:Concept` | Ontology — Person, CreditFacility, LimitEvent, Drawdown, Feature, Operator, Binding, RiskSignal, ComplianceCase, Jurisdiction | 11 (frozen schema) |
| `:Feature` | Derived/computed signal a rule reads (subtype of `:Concept`) | ~40 in v1 |
| `:ReasonCode` | Standardised explanation token for adverse-action notices | ~20 in v1 |
| `:Jurisdiction` | Regulatory context (US-NJ, US-MI, UK, …) | 1 in v1 (US), grows per market |
| `:RuleProposal` | Tier-3-agent-suggested rule, pending human review | rare, transient |
| `:Reference` | External authority (regulation, research paper, standard) | ~15 |

### 2.2 Edge types

| Edge | From → To | Meaning |
|---|---|---|
| `READS` | `:Rule` → `:Concept`/`:Feature` | Rule's condition references this signal |
| `MUTATES` | `:Rule` → `:Concept` | Rule's effect changes this entity (e.g. `CreditFacility`) |
| `CARRIES` | `:Rule` → `:ReasonCode` | When this rule fires, this code goes on the `limit_event` |
| `GOVERNED_BY` | `:Rule` → `:Jurisdiction` | Rule applies in this regulatory context |
| `CITES` | `:Rule` → `:Reference` | Threshold/condition justified by this authority |
| `SUPERSEDES` | `:Rule` → `:Rule` | New version replaces old; old kept for replay |
| `OVERRIDES` | `:RuleOverride` → `:Rule` | Operator-specific tightening of a global rule |
| `PROPOSED_BY` | `:RuleProposal` → `:Agent` | Tier-3 origin of a candidate rule |

### 2.3 `:Rule` node — full property spec

```cypher
(:Rule {
  id:                 string,        // UUID, immutable
  name:               string,        // e.g. 'velocity_24h_cap'
  version:            int,           // monotonic; SUPERSEDES edge to prior
  status:             string,        // draft | shadow | active | deprecated | archived
  tier:               int,           // 1 (hard) | 2 (declarative) | 3 (agent-only)
  effect:             string,        // increase | decrease | freeze | unfreeze | block_drawdown | revoke | reinstate | alert | require_review
  priority:           int,           // 0..1000; higher wins on conflict (see §6)
  condition_dsl:      string,        // CEL expression — see §4
  effect_args:        map,           // params for the effect (e.g. {"new_limit_pct": 0.5})
  threshold_provenance: string,      // see §10.1
  description:        string,        // human-readable, surfaced in audit
  jurisdiction_scope: list<string>,  // empty = global
  operator_scope:     list<string>,  // empty = all operators
  segment_scope:      list<string>,  // empty = all segments
  shadow_until:       timestamp,     // when status flips draft→shadow→active
  source_files:       list<string>,  // YAML file path
  workspace:          string,        // partitioning
  created_at:         timestamp,
  created_by:         string,
  embedding:          vecf32(768)    // Jina Code v2 of name+description+condition
})
```

### 2.4 `:ReasonCode` node — full property spec

```cypher
(:ReasonCode {
  code:               string,        // SCREAMING_SNAKE — primary key
  description:        string,        // human-readable for adverse-action notice
  ecoa_category:      string,        // ECOA Reg B principal-reason taxonomy
  jurisdiction_scope: list<string>,  // empty = global
  workspace:          string,
  embedding:          vecf32(768)
})
```

ECOA Reg B §1002.9(b)(2) requires the *principal reason(s)* be disclosed.
Every `:ReasonCode.description` must be a notice-grade sentence, not an
internal slug.

### 2.5 `:Jurisdiction` node

```cypher
(:Jurisdiction {
  code:               string,        // 'US-NJ', 'US-MI', 'UK', 'EU'
  name:               string,
  regulator:          string,        // 'NJDGE', 'UKGC', 'EU-AIA'
  rule_set_version:   string,        // pinned regulatory rule-pack
  references:         list<string>   // statute URLs
})
```

### 2.6 `:Reference` node

External authority citation — every threshold should `CITES` at least one.

```cypher
(:Reference {
  id:                 string,
  source:             string,        // 'playtech_moh_2021' | 'nice_ng248' | 'ukgc_affordability_2022' | 'cen_tc_456' | 'ecoa_reg_b' | 'gli_19_v3' | 'operator_policy' | 'ml_derived'
  title:              string,
  url:                string,
  published_at:       date
})
```

---

## 3. The three tiers (anchored on spec §3.3)

Every limit change writes one row to `credit.limit_event` with a populated
`trigger_source`. The three tiers differ in *how* the decision is made,
not *where* it is recorded.

| Tier | Eval mechanism | Latency | When used | `trigger_source` value |
|---|---|---|---|---|
| **1 · Hard limits** | Compiled Boolean check in process | <1ms | Regulatory invariants that must never be violated (KYC fail, sanctions hit, jurisdictional ban) | `rules_engine` (tier=1 in event extras) |
| **2 · Declarative rules** | CEL expression over feature snapshot, evaluated from DragonflyDB cache | 1–5ms P99 | The bulk of the rule library — velocity, affordability, behavioural markers | `rules_engine` (tier=2) |
| **3 · LangGraph agent** | Tier-3 agent retrieves applicable `:Rule` nodes via GraphRAG, reasons, proposes a `limit_event` for human review or autonomous commit | 2–30s | Edge cases, novel patterns, rule proposals | `rules_engine` (tier=3) — agent run_id in extras |

All three tiers **read the same `:Rule` graph**. Tier 2 evaluates rules
deterministically from the compiled cache. Tier 3 retrieves rules
semantically (via embeddings + graph neighborhood) to reason about cases
the deterministic evaluator already handled or escalated.

---

## 4. Hot-path: compile → cache → evaluate

### 4.1 Compile pipeline

```
ontology/rules/*.yaml
        │
        ▼
   CI: yaml-lint → schema-validate → embedding-refresh → cypher MERGE
        │
        ▼
  FalkorDB (source of truth)  ◄── recall_smoke_test gates merge
        │
        ▼
   compile-job (on every :Rule write)
        │
        ▼
   AST + effect-binding bytecode
        │
        ▼
   DragonflyDB hash: rule:{id} → {compiled_blob, version, tier, priority}
                     rule_index:active → SET of active rule_ids
                     rule_index:operator:{op_id} → SET of overrides
```

Compile runs on rule promotion (status → active). The artifact in cache is
a **CEL AST + effect-binding tuple**, not a Python pickle (cross-language,
sandbox-safe).

### 4.2 DragonflyDB cache layout

```
KEY                                  VALUE
---                                  -----
rule:{rule_id}                       msgpack {ast, effect, args, version, priority}
rule_index:active:{jurisdiction}     redis SET of rule_ids
rule_index:tier:{1|2}                redis SET of rule_ids
rule_override:{operator_id}:{rule_id} msgpack {threshold_overrides}
feature:{person_id}:{feature_name}   msgpack {value, computed_at, ttl_s}
feature_index:{person_id}            redis HASH of all current features
```

Online features (`velocity_24h`, `deposit_calendar_density_30d`, etc.)
are refreshed by a **feature-projector** subscribing to Postgres LISTEN
events on `wallet.ledger_entry` and `credit.drawdown`.

### 4.3 Evaluate path (≤5ms P99 target)

```
1. Event lands (drawdown_request | deposit_event | limit_review_due)
2. evaluator.run(event):
   a. Load person.features hash from DragonflyDB        (~0.3ms)
   b. Load active rule_ids for jurisdiction              (~0.1ms)
   c. For each rule_id: evaluate compiled CEL AST       (~2ms total at 50 rules)
   d. Apply priority + conflict resolution               (~0.1ms)
   e. If effect ≠ noop: open Postgres txn → write
      credit.limit_event + update credit.facility       (~2ms)
   f. Publish post-commit event to Postgres outbox      (~0.5ms)
3. Total budget: 5ms P99
```

The latency benchmark before pilot launch (Days 76–90, ADR open question
`oq-falkordb-rule-latency`) validates this number with a 10× headroom
synthetic load.

---

## 5. Rule lifecycle & versioning

### 5.1 Status state machine

```
   draft  ──[PR review]──►  shadow  ──[N days clean]──►  active
                              │                            │
                              │                            ├──[supersede]──► deprecated ──[90d]──► archived
                              │                            │
                              └──[reject]──► archived  ────┘
```

- **draft** — exists in FalkorDB but not in `rule_index:active`. Tier 3 can retrieve it for reasoning but it never fires deterministically.
- **shadow** — evaluated for every event; outcome written to `credit.rule_shadow_log` (Postgres) but **does not** mutate `credit.facility`. Used to measure precision/recall against existing rules and human decisions.
- **active** — in `rule_index:active`; outcomes hit production.
- **deprecated** — removed from `rule_index:active`; kept indefinitely for replay-explainability of historic events.
- **archived** — fully tombstoned (still queryable for audit, but `embedding` cleared to save space).

### 5.2 Versioning policy

`:Rule` nodes are **immutable**. A change creates a new `:Rule` with
`version = previous + 1` and a `SUPERSEDES` edge to the prior. This
preserves explainability for any historic `credit.limit_event` whose
`rule_id` points at an old version.

The CI guarantee: a `credit.limit_event` whose `created_at = T` can
always be re-explained by traversing to the `:Rule` that was `active`
at time `T`, without needing to roll back the graph.

---

## 6. Effect vocabulary

Per spec §3.3 `credit.limit_event.change_type` and `credit.rule.rule_type`,
extended for non-mutating effects:

| Effect | Mutates `facility`? | Used by |
|---|---|---|
| `increase` | yes (raise `current_limit`) | Tier 2 underwriting rules |
| `decrease` | yes (lower `current_limit`) | Tier 2 risk rules |
| `freeze` | yes (set `status='frozen'`) | Tier 1 + Tier 2 |
| `unfreeze` | yes | Tier 2 + manual_underwriter |
| `block_drawdown` | no — rejects single drawdown event without changing limit | Tier 1 (per-event veto) |
| `revoke` | yes (set `status='closed'`) | Tier 1 (sanctions, regulator order) |
| `reinstate` | yes | manual_underwriter only |
| `alert` | no — emits `RiskSignal` row, no facility change | Tier 2/3 (precursor signals) |
| `require_review` | no — sets `facility.next_review_due = now()` | Tier 2/3 |

**Conflict resolution** (when multiple rules fire on one event):

1. Tier 1 effects always win over Tier 2.
2. Within a tier: most-restrictive wins (`revoke > freeze > block_drawdown > decrease > require_review > alert > increase`).
3. Within same restrictiveness: highest `priority` wins.
4. Within same priority: deterministic by `rule_id` lex order (so replay is stable).

All firing rules are recorded in `credit.limit_event.contributing_rules`
(jsonb array); only the *winning* rule is the `rule_id` foreign key.

---

## 7. Trigger semantics

Each `:Rule` declares one or more triggers:

| Trigger | Source | Latency budget |
|---|---|---|
| `on_drawdown_request` | i2c authorisation webhook | inline, must respond <100ms |
| `on_deposit_event` | wallet.ledger_entry insert (LISTEN) | async, <2s |
| `on_kyc_event` | identity domain | async, <5s |
| `on_session_event` | activity ingest | async, <5s |
| `scheduled_daily` | cron | minutes |
| `scheduled_weekly` | cron | minutes |
| `on_limit_review_due` | facility.next_review_due cron | minutes |

The `condition_dsl` may reference features that require recent
recomputation. The compile pipeline fails any rule whose features have a
freshness SLA looser than the trigger's latency budget.

---

## 8. Explainability (backward traversal)

Every `credit.limit_event` row ships with enough graph anchors to
reconstruct the decision deterministically:

```cypher
// Given a limit_event_id, reproduce the explanation
MATCH (e:LimitEvent {id: $event_id})-[:TRIGGERED_BY]->(r:Rule)
OPTIONAL MATCH (r)-[:READS]->(c:Concept)
OPTIONAL MATCH (r)-[:CARRIES]->(rc:ReasonCode)
OPTIONAL MATCH (r)-[:CITES]->(ref:Reference)
RETURN
  r.name             AS rule,
  r.version          AS rule_version,
  r.condition_dsl    AS condition,
  collect(DISTINCT c.name)  AS features_read,
  collect(DISTINCT rc.code) AS reason_codes,
  collect(DISTINCT rc.description) AS notice_text,
  collect(DISTINCT ref.source) AS authorities
```

The output assembles the **ECOA Reg B §1002.9 adverse-action notice**:
principal reason(s) (`reason_codes` + `notice_text`), with the rule and
authority for audit.

---

## 9. Promotion path Tier-3 → Tier-2

When a Tier-3 agent identifies a recurring pattern not covered by an
existing rule, it does **not** fire a new effect. It writes a
`:RuleProposal` node:

```
(:RuleProposal {
  candidate_name, candidate_condition_dsl, candidate_effect,
  observed_pattern, supporting_event_ids, agent_run_id,
  proposed_by, proposed_at, status: 'awaiting_review'
})
```

The proposal surfaces in the credit-risk team review queue (Postgres
view over `:RuleProposal WHERE status='awaiting_review'`). On approval,
a human authors the YAML in `ontology/rules/`, the PR runs through CI,
and the new `:Rule` enters `shadow` for N days before going `active`.

Agents never bypass this path. The patent's auditability claim depends
on every active rule having a human-signed YAML in git.

---

## 10. The rule library

### 10.1 Threshold provenance enum

Every rule's `threshold_provenance` field cites *why this number*:

| Value | Meaning |
|---|---|
| `playtech_moh_2021` | Empirical feature-importance ranking from Playtech BetBuddy *Industry Research Brief Vol 2(1)*, Dec 2021 |
| `nice_ng248` | NICE Guideline NG248 (Jan 2025) — clinical risk markers |
| `cen_tc_456` | European voluntary standard (in development; reserved) |
| `ukgc_affordability_2022` | UKGC affordability check guidance |
| `ecoa_reg_b` | 12 CFR §1002.9 — adverse-action notice requirements |
| `nj_dge` | NJDGE technical standards |
| `aml_bsa_sar` | FinCEN BSA/AML SAR thresholds |
| `gli_19_v3` | Gaming Labs International Interactive Gaming Systems std |
| `operator_policy` | Operator-specified threshold (in `:RuleOverride`) |
| `ml_derived` | Model-trained threshold (post-pilot only) |

### 10.2 Rule categories (Phase 1 v1 — Days 0–90)

The Playtech research gives us empirical weights. The rule library is
organised by feature category in **descending order of predictive
importance**:

| Category | Playtech aggregate weight | v1 rule count |
|---|---|---|
| Depositing patterns | 30% | 6 |
| Frequency of play | 18% | 4 |
| Session time | 12% | 2 |
| Loss outcomes | 10% | 2 |
| RG-tool usage | 8% | 3 |
| Bet count + variability | 13% | 1 |
| Bet amount | 5% | 1 |
| Game selection | 4% | 0 (deferred to v2) |
| Declined deposits | 4% | 1 (low-priority, supporting only) |
| Night play | 2% | 1 (alert-only) |
| **Operational hard limits** (not in Playtech — ours) | — | 5 |
| **Velocity / utilisation / affordability / concentration** | — | 5 |
| **KYC / regulatory** | — | 4 |
| **AML / structuring** | — | 2 |
| **Categorical risk (NICE NG248)** | — | 4 |
| **Total v1** | | **41** |

### 10.3 v1 rules — full specification

#### Tier 1 — Hard limits (regulatory invariants)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R001 | `kyc_failed_block` | `person.kyc_status in ['rejected','expired']` | `block_drawdown` | `KYC_FAIL` | `gli_19_v3` |
| R002 | `sanctions_hit_revoke` | `person.sanctions_flag == true` | `revoke` | `SANCTIONS_HIT` | `aml_bsa_sar` |
| R003 | `jurisdiction_prohibited_block` | `person.jurisdiction_code in jurisdiction.banned_list` | `block_drawdown` | `JURISDICTION_BANNED` | `nj_dge` |
| R004 | `self_exclusion_active_block` | `person.self_excluded_until > now()` | `block_drawdown` | `SELF_EXCLUDED` | `ukgc_affordability_2022` |
| R005 | `age_verification_block` | `person.age < 21 AND jurisdiction == 'US-NJ'` | `block_drawdown` | `AGE_GATE` | `nj_dge` |

#### Tier 2 — Operational velocity & affordability

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R010 | `velocity_24h_cap` | `feature.drawdown_sum_24h > facility.current_limit * 0.5` | `freeze` | `VELOCITY_SPIKE` | `operator_policy` |
| R011 | `utilisation_85_freeze` | `facility.utilisation_pct >= 85` | `freeze` | `UTILISATION_HIGH` | `operator_policy` |
| R012 | `affordability_low_block` | `facility.affordability_score < 30` | `block_drawdown` | `AFFORD_BREACH` | `ukgc_affordability_2022` |
| R013 | `affordability_drop_review` | `feature.affordability_score_delta_30d < -25` | `require_review` | `AFFORD_DROP` | `ukgc_affordability_2022` |
| R014 | `concentration_single_operator` | `feature.share_of_drawdown_top_operator_30d > 0.8` | `require_review` | `CONCENTRATION_HIGH` | `operator_policy` |

#### Tier 2 — Depositing patterns (Playtech rank #1, #2, #3, #8 — 30% aggregate weight)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R020 | `deposit_calendar_density_high` | `feature.deposit_calendar_density_30d > 0.5` | `require_review` | `DEPOSIT_DENSITY` | `playtech_moh_2021` |
| R021 | `deposits_per_day_burst` | `feature.deposits_count_24h >= 5` | `alert` | `DEPOSIT_BURST` | `playtech_moh_2021` |
| R022 | `deposit_amount_increase_streak` | `feature.deposit_amount_increases_30d >= 3` | `require_review` | `DEPOSIT_ESCALATION` | `playtech_moh_2021` |
| R023 | `deposit_post_loss_chase` | `feature.deposit_within_15min_of_loss_count_7d >= 3` | `decrease` | `LOSS_CHASE` | `playtech_moh_2021` |
| R024 | `deposit_amount_step_change` | `feature.deposit_amount_p95_7d > feature.deposit_amount_p95_90d * 2` | `require_review` | `DEPOSIT_STEP_UP` | `playtech_moh_2021` |
| R025 | `weekly_deposit_count_trend_up` | `feature.deposit_count_trend_4w > 0.5` | `alert` | `DEPOSIT_TREND_UP` | `playtech_moh_2021` |

#### Tier 2 — Frequency of play (Playtech rank #1, #4, #7 — 18% aggregate)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R030 | `play_frequency_recent_high` | `feature.play_sessions_count_7d > feature.play_sessions_count_p95_cohort` | `alert` | `FREQ_HIGH` | `playtech_moh_2021` |
| R031 | `play_frequency_trend_consistent_up` | `feature.play_frequency_trend_consistency_8w > 0.7 AND feature.play_frequency_slope_8w > 0` | `require_review` | `FREQ_TREND_UP` | `playtech_moh_2021` |
| R032 | `play_frequency_burst` | `feature.play_sessions_count_7d > feature.play_sessions_count_30d / 4 * 2` | `alert` | `FREQ_BURST` | `playtech_moh_2021` |
| R033 | `play_active_days_calendar_density` | `feature.active_days_30d > 25` | `require_review` | `ACTIVE_DAYS_HIGH` | `playtech_moh_2021` |

#### Tier 2 — Session time (Playtech rank #5 — 12% aggregate)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R040 | `session_time_average_high` | `feature.avg_session_minutes_7d > 240` | `require_review` | `SESSION_LONG_AVG` | `playtech_moh_2021` |
| R041 | `single_session_marathon` | `feature.max_session_minutes_24h > 360` | `alert` | `SESSION_MARATHON` | `playtech_moh_2021` |

#### Tier 2 — Loss outcomes (Playtech rank — 10% aggregate)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R050 | `net_loss_velocity_high` | `feature.net_loss_7d > facility.current_limit * 0.3` | `require_review` | `LOSS_VELOCITY` | `playtech_moh_2021` |
| R051 | `loss_chasing_pattern` | `feature.bet_size_increase_after_loss_count_7d >= 5` | `decrease` | `CHASING_LOSSES` | `playtech_moh_2021` |

#### Tier 2 — RG-tool usage (Playtech rank #6 — 8% aggregate)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R060 | `limit_change_burst` | `feature.limit_increase_requests_30d >= 3` | `require_review` | `LIMIT_THRASH` | `playtech_moh_2021` |
| R061 | `self_exclusion_recent_lapse` | `feature.days_since_self_exclusion_lifted < 90` | `decrease` | `RECENT_SE` | `nice_ng248` |
| R062 | `cooling_off_lifted_recent` | `feature.days_since_cooling_off_lifted < 14` | `alert` | `COOLING_OFF_RECENT` | `nice_ng248` |

#### Tier 2 — Bet patterns (~13% aggregate)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R070 | `bet_size_variance_extreme` | `feature.bet_size_cv_7d > 2.0` | `alert` | `BET_VOLATILE` | `playtech_moh_2021` |
| R080 | `bet_amount_step_up` | `feature.bet_amount_p95_7d > feature.bet_amount_p95_90d * 3` | `require_review` | `BET_AMOUNT_UP` | `playtech_moh_2021` |

#### Tier 2 — Declined deposits (Playtech rank #9 — 4% aggregate, supporting only)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R090 | `declined_deposits_burst` | `feature.declined_deposit_count_24h >= 3` | `alert` | `DECLINE_BURST` | `playtech_moh_2021` |

> ⚠️ **Note**: Industry intuition over-weights this signal. Playtech
> empirics rank it 9th. Effect is `alert` (not `freeze`); other rules
> must corroborate before action.

#### Tier 2 — Night play (Playtech rank #11 — 2%, alert-only)

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R100 | `night_play_pattern` | `feature.bets_during_1am_5am_pct_30d > 0.4` | `alert` | `NIGHT_PLAY` | `playtech_moh_2021` |

#### Tier 2 — KYC lifecycle

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R110 | `kyc_expiring_soon` | `person.kyc_expires_at < now() + 14d` | `alert` | `KYC_EXPIRING_SOON` | `gli_19_v3` |
| R111 | `kyc_expired_freeze` | `person.kyc_expires_at < now()` | `freeze` | `KYC_EXPIRED` | `gli_19_v3` |
| R112 | `pep_flag_review` | `person.pep_flag == true AND limit_change.effect == 'increase'` | `require_review` | `PEP_REVIEW` | `aml_bsa_sar` |
| R113 | `kyc_tier_insufficient` | `person.kyc_tier == 'tier_0' AND drawdown.amount > 1000` | `block_drawdown` | `KYC_TIER_LOW` | `gli_19_v3` |

#### Tier 2 — AML / structuring

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R120 | `single_deposit_sar_threshold` | `deposit.amount >= 10000` | `require_review` | `AML_SAR_THRESHOLD` | `aml_bsa_sar` |
| R121 | `structuring_pattern` | `feature.deposits_just_under_sar_count_7d >= 3` | `require_review` | `STRUCTURING_SUSPECT` | `aml_bsa_sar` |

#### Tier 2 — NICE NG248 categorical risk contexts

| ID | name | Condition | Effect | Reason | Provenance |
|---|---|---|---|---|---|
| R130 | `pgsi_score_elevated` | `person.screening_pgsi_score >= 8` | `decrease` | `PGSI_ELEVATED` | `nice_ng248` |
| R131 | `sogs_score_elevated` | `person.screening_sogs_score >= 5` | `decrease` | `SOGS_ELEVATED` | `nice_ng248` |
| R132 | `safeguarding_alert_external` | `person.safeguarding_alert == true` | `freeze` | `SAFEGUARDING` | `nice_ng248` |
| R133 | `self_disclosed_financial_concern` | `person.self_disclosed_financial_concern == true` | `decrease` | `SELF_DISCLOSED_FIN` | `nice_ng248` |

### 10.4 v2 expansion (post-pilot)

Reserved for ML-derived threshold tightening, game-selection signals,
multi-operator velocity composition, and CEN/TC 456 marker categories
once the standard publishes. Tracked in `ontology/rules/v2/` (empty in
v1).

---

## 11. YAML source-of-truth schema

Per ADR-013, every `:Rule` is authored as a YAML file under
`ontology/rules/`. CI applies the file to FalkorDB and refreshes the
embedding. Schema:

```yaml
id: R020                                # stable; matches :Rule.name suffix
name: deposit_calendar_density_high
version: 1
status: shadow                          # draft | shadow | active | deprecated | archived
tier: 2
effect: require_review
priority: 500
condition_dsl: |
  feature.deposit_calendar_density_30d > 0.5
effect_args: {}
threshold_provenance: playtech_moh_2021
description: >
  Player deposited on more than half of the last 30 calendar days. Per
  Playtech BetBuddy 2021 empirical research (~9.5% feature importance,
  present in 100% of marker-of-harm models), calendar density of
  depositing is the second-strongest individual predictor of serious
  self-exclusion.
jurisdiction_scope: []                  # empty = global
operator_scope: []
segment_scope: []
reads:
  - feature.deposit_calendar_density_30d
mutates: []                             # require_review doesn't mutate facility
carries:
  - DEPOSIT_DENSITY
governed_by:
  - US-NJ
cites:
  - playtech_moh_2021
shadow_until: 2026-06-15T00:00:00Z      # auto-promote to active after this date
created_by: travis@responsible.tech
```

The CI pipeline:

1. `yamllint` — surface syntax errors
2. `python -m vm.rules.schema_validate` — schema check
3. `python -m vm.rules.dsl_compile` — CEL parse + feature-existence check
4. `python -m vm.rules.embed_refresh` — recompute `:Rule.embedding`
5. `cypher-runner` — `MERGE (:Rule)` and edge upserts in FalkorDB
6. `python -m vm.rules.recall_smoke_test` — verify the rule is retrievable by intended query (the gate that prevents silent regressions)
7. `python -m vm.rules.shadow_log_init` — open shadow-log table partition

A rule that fails any step blocks the PR.

---

## 12. Seeding & operational provenance

> **This is the contract with regulators.** Every active rule has a
> traceable lineage: YAML in git → CI run → FalkorDB upsert → embedding
> refresh → vector-index registration → recall smoke-test passes → rule
> goes live. If any link breaks, the rule does not enter production.
> Audit reproducibility hinges on this chain being deterministic and
> idempotent.

### 12.1 The seed pipeline (in execution order)

```
ontology/references/*.yaml      ──┐
ontology/reason-codes/*.yaml    ──┤
ontology/concepts/*.yaml        ──┼──►  CI: yamllint + schema-validate
ontology/jurisdictions/*.yaml   ──┤              │
ontology/rules/*.yaml           ──┘              ▼
                                          for each entry:
                                            • server._embed(text)  → 768-d vec
                                            • MERGE node (idempotent on stable key)
                                            • SET properties + embedding
                                            • MERGE typed edges to neighbours
                                                 │
                                                 ▼
                                  CALL db.idx.vector.queryNodes
                                  → recall smoke test gates merge
                                                 │
                                                 ▼
                                       compile-job → DragonflyDB cache
```

The reference implementation is `seed_v1_rules_engine.py`, which is the
canonical seeder for new workspaces and the template for CI.

### 12.2 Order matters — edges depend on targets

Seed the labels in this order or edge MERGEs will silently fail (creating
the *target* node as a stub):

1. `:Reference` — no in-edges; cited by rules
2. `:ReasonCode` — referenced by rules via `CARRIES`
3. `:Jurisdiction` — referenced by rules via `GOVERNED_BY`
4. `:Concept` / `:ConceptRef` (feature-path nodes) — referenced via `READS` / `MUTATES`
5. `:Rule` — creates all outbound typed edges last, when targets exist

### 12.3 Vector indexes are required (the silent-failure trap)

Writing an `embedding` property is **not enough**. Each label that needs
semantic recall must have a vector index registered:

```cypher
CREATE VECTOR INDEX FOR (n:Rule)       ON (n.embedding)
  OPTIONS {dimension: 768, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (n:ReasonCode) ON (n.embedding)
  OPTIONS {dimension: 768, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (n:Reference)  ON (n.embedding)
  OPTIONS {dimension: 768, similarityFunction: 'cosine'};
```

Without the index, `db.idx.vector.queryNodes` silently returns nothing.
CI must verify index presence on the labels it just seeded.

### 12.4 Idempotency contract

Every node uses MERGE on a stable composite key:

| Label | Merge key |
|---|---|
| `:Rule` | `(id, workspace)` — `R001`, `R023`, etc. |
| `:ReasonCode` | `(code, workspace)` — `LOSS_CHASE`, `KYC_FAIL`, etc. |
| `:Reference` | `(id, workspace)` — `playtech_moh_2021`, etc. |
| `:Jurisdiction` | `(code, workspace)` — `US-NJ`, etc. |
| `:ConceptRef` | `(path, workspace)` — `feature.deposit_calendar_density_30d`, etc. |

Re-running the seeder over identical YAML produces zero structural
changes. Re-running with modified YAML rewrites SET fields (description,
condition_dsl, embedding, …) but never duplicates the node. CI is safe
to re-run on any merge.

### 12.5 What the v1 seed actually contains (verified)

Live counts after `seed_v1_rules_engine.py` against workspace
`responsible-technology`:

| Node label | Count | Source |
|---|---|---|
| `:Rule` | **41** | 4 YAML bundles (tier1, velocity, behavioural, compliance) |
| `:ReasonCode` | **41** | `_all_reason_codes.yaml` |
| `:Reference` | **9** | `_v1_references.yaml` |
| `:Jurisdiction` | **1** | US-NJ (inline in seeder) |
| `:ConceptRef` | **49** | derived from `reads:` / `mutates:` paths in rules |

| Edge type | Count | Meaning |
|---|---|---|
| `READS` | 52 | rule reads a concept/feature |
| `CARRIES` | 41 | rule carries a reason code (one per rule) |
| `GOVERNED_BY` | 41 | rule scoped to a jurisdiction |
| `CITES` | 42 | rule cites an authority |
| `MUTATES` | 11 | rule mutates a concept (only mutating effects) |

Rule distribution by tier × effect:

| Tier | Effect | Count |
|---|---|---|
| 1 | `block_drawdown` | 4 |
| 1 | `revoke` | 1 |
| 2 | `alert` | 10 |
| 2 | `block_drawdown` | 2 |
| 2 | `decrease` | 6 |
| 2 | `freeze` | 4 |
| 2 | `require_review` | 14 |

Rule distribution by `threshold_provenance` (the audit pivot):

| Provenance | Rules | Sample |
|---|---|---|
| `playtech_moh_2021` | **19** | `deposit_calendar_density_high`, `play_frequency_trend_consistent_up` |
| `nice_ng248` | **6** | `pgsi_score_elevated`, `self_exclusion_recent_lapse` |
| `aml_bsa_sar` | **4** | `sanctions_hit_revoke`, `structuring_pattern` |
| `gli_19_v3` | **4** | `kyc_failed_block`, `kyc_expired_freeze` |
| `ukgc_affordability_2022` | **3** | `affordability_low_block`, `affordability_drop_review` |
| `operator_policy` | **3** | `velocity_24h_cap`, `concentration_single_operator` |
| `nj_dge` | **2** | `jurisdiction_prohibited_block`, `age_verification_block` |

### 12.6 Reason codes — the regulatory contract

Every `:ReasonCode.description` is **directly fit for the ECOA Reg B
§1002.9 adverse-action notice**. Internal slugs are forbidden — the
description is what the consumer reads in the printed letter.

ECOA category breakdown (per Reg B principal-reason taxonomy):

| ECOA category | Count | Examples |
|---|---|---|
| `information_other` | 19 | `DEPOSIT_DENSITY`, `FREQ_HIGH`, `NIGHT_PLAY` |
| `insufficient_capacity` | 8 | `AFFORD_BREACH`, `LOSS_CHASE`, `VELOCITY_SPIKE` |
| `regulatory_prohibition` | 7 | `SANCTIONS_HIT`, `JURISDICTION_BANNED`, `PEP_REVIEW` |
| `incomplete_application` | 4 | `KYC_FAIL`, `KYC_EXPIRING_SOON`, `KYC_TIER_LOW` |
| `customer_request` | 3 | `SELF_EXCLUDED`, `RECENT_SE`, `COOLING_OFF_RECENT` |

CI validates that every reason-code description is non-empty, ends with
a period, and contains no internal slugs. A code with a thin description
blocks the PR.

### 12.7 References — the citation backbone

Every threshold answers "**why this number?**" via a `:Reference` node.
This is what makes the engine defensible in front of NJDGE, the CFPB,
or a class-action plaintiff's expert witness.

| Reference ID | Source | Used by |
|---|---|---|
| `playtech_moh_2021` | Playtech BetBuddy 2021 empirical research | 19 rules (all behavioural) |
| `nice_ng248` | NICE Guideline NG248 (Jan 2025) | 6 rules (PGSI, SOGS, NICE categorical) |
| `cen_tc_456` | EU voluntary standard (in development) | 0 (reserved) |
| `ukgc_affordability_2022` | UKGC affordability check guidance | 3 rules |
| `ecoa_reg_b` | 12 CFR §1002 | governs reason-code descriptions |
| `nj_dge` | NJDGE technical standards | 2 rules |
| `aml_bsa_sar` | FinCEN BSA/AML SAR threshold | 4 rules |
| `gli_19_v3` | GLI-19 Interactive Gaming v3.0 | 4 rules |
| `operator_policy` | RT default + per-operator overrides | 3 rules |

The killer regulator query — *"show me everything in your engine that
derives from Playtech research"* — is one Cypher line:

```cypher
MATCH (rule:Rule)-[:CITES]->(ref:Reference {source: 'playtech_moh_2021'})
WHERE rule.workspace = 'responsible-technology'
RETURN rule.id, rule.name, rule.threshold_provenance,
       rule.condition_dsl, rule.description;
```

Returns 19 rows. *That is auditability by construction.*

### 12.8 Seed-verification queries (CI must run, must return zero rows)

```cypher
-- Every active rule must carry exactly one reason code
MATCH (r:Rule {status: 'active'})
OPTIONAL MATCH (r)-[c:CARRIES]->()
WITH r, count(c) AS n WHERE n <> 1
RETURN r.id AS missing_or_multiple_reason_code;

-- Every active rule must cite at least one reference
MATCH (r:Rule {status: 'active'})
OPTIONAL MATCH (r)-[c:CITES]->()
WITH r, count(c) AS n WHERE n = 0
RETURN r.id AS uncited_rule;

-- Every reason code must have a notice-grade description (≥30 chars)
MATCH (rc:ReasonCode)
WHERE rc.description IS NULL OR length(rc.description) < 30
RETURN rc.code AS thin_description;

-- Every rule must have a 768-d embedding
MATCH (r:Rule)
WHERE r.embedding IS NULL
RETURN r.id AS missing_embedding;

-- Every rule's :CITES target must exist (no dangling edges)
MATCH (r:Rule)
WHERE NOT EXISTS { MATCH (r)-[:CITES]->(:Reference) }
RETURN r.id AS rule_with_no_citation;

-- Vector index must exist for :Rule, :ReasonCode, :Reference
CALL db.indexes() YIELD label, properties
WITH label
WHERE label IN ['Rule', 'ReasonCode', 'Reference']
WITH collect(label) AS indexed
RETURN [l IN ['Rule','ReasonCode','Reference'] WHERE NOT l IN indexed] AS missing_indexes;
```

Each query must return zero rows (or empty list for the index check).
Non-zero blocks the merge.

### 12.9 Bootstrapping a new operator / customer workspace

When onboarding a new operator (or instantiating Virtual Marker for a
new RT customer), the seed pipeline runs **once per workspace**:

```
1. CREATE (:Workspace {id: <new_op_id>})
2. Replay the YAML library against the new workspace
   (defaults = global rules; overrides = operator's tightening)
3. Apply :RuleOverride nodes from ontology/overrides/<operator>.yaml
4. Run the §12.8 verification queries
5. Compile rules → DragonflyDB cache for that workspace
6. Open the gate
```

Total time per operator onboarding: ~30s YAML pass + ~1 min embedding
refresh + ~10s compile = **under 2 minutes** for a fully-seeded,
verifiable rules engine. Faster than a typical operator's KYC
integration handshake.

This is the core of the patent's portability claim: the rules engine
is not built per-customer; it is **seeded** per-customer from a single
canonical source.

---

## 13. Customer-overlay model

Operators can tighten (never loosen) global rules via `:RuleOverride`
nodes:

```cypher
(:RuleOverride {
  rule_id: 'R010',
  operator_id: 'op_dk',
  threshold_overrides: {drawdown_sum_24h_pct: 0.3},  // override 0.5 → 0.3
  effective_from: timestamp,
  effective_to: timestamp,
  reason: 'DraftKings policy: stricter velocity for tier-2 customers',
  approved_by: 'compliance@dk.com'
})-[:OVERRIDES]->(:Rule {id: 'R010'})
```

The compile pipeline materialises overrides into per-operator entries in
DragonflyDB (`rule_override:{operator_id}:{rule_id}`). The evaluator
checks for an override before reading the global rule.

Loosening is structurally rejected: an override can only make a
threshold *more* restrictive (compile-time check). This protects RT
from operator pressure to relax limits in ways that would create
regulatory exposure for the platform.

---

## 14. Backtest / simulation harness

Before any rule changes from `shadow` to `active`, the candidate is
replayed against the last 90 days of `wallet.ledger_entry` +
`credit.drawdown` + `credit.limit_event` history:

```
backtest.run(rule_id='R020', from='2026-01-27', to='2026-04-27')
  → outputs: would-have-fired count, would-have-conflicted-with rules,
             precision vs human-decided limit_events labelled as risky
```

Reports surface in the credit-risk team review queue. A rule cannot be
promoted to `active` without a backtest report attached to its YAML PR.

---

## 15. Open decisions (TBD)

| ID | Question | Owner | Decide by |
|---|---|---|---|
| OQ-15 | Compiled CEL vs OPA bundle for cache artifact | Engineering | Day 14 |
| OQ-16 | Per-operator vs per-segment `:RuleOverride` granularity | Product | Day 21 |
| OQ-17 | Online vs batch refresh for slow features (e.g. `affordability_score_delta_30d`) | Engineering | Day 21 |
| OQ-18 | Backtest replay infrastructure: stream-replay vs DuckDB-over-snapshot | Engineering | Day 28 |
| OQ-19 | Tier-3 agent autonomy threshold for non-mutating effects (`alert`, `require_review`) — auto-fire or always propose? | Product + Compliance | Day 35 |

---

## 16. Spec coverage map — `:SpecRequirement` nodes

The full spec (PDF §2 + §3 + §5.2 + §6 + §7 + §8 + §9) is mirrored into
the workspace as `:SpecRequirement` nodes so that "are we implementing
the spec?" is one Cypher query, not a doc grep.

### 16.1 What's stored (78 nodes)

| Kind | Count | Source section |
|---|---|---|
| `domain` | 8 | §2 — the eight core data domains |
| `table` | 29 | §3 + §3.8 — every named table in the spec |
| `principle` | 6 | §6 — Responsible Technology principles |
| `api_endpoint` | 5 | §5.2 — standardised operator API |
| `event_topic` | 18 | §7 — canonical Kafka topics |
| `build_stage` | 6 | §8 — recommended build sequence |
| `open_decision` | 6 | §9 — open data-architect decisions |

Edges:
- `(:SpecRequirement table) -[:BELONGS_TO]-> (:SpecRequirement domain)` — 29
- `(:SpecRequirement table) -[:REALIZES]-> (:Concept)` — 13 (where the spec table maps onto the agent-facing ontology)
- `(:SpecRequirement build_stage) -[:DEPENDS_ON]-> (:SpecRequirement build_stage)` — 5

Source of truth: `ontology/spec-requirements/_v1_spec_requirements.yaml`.
Seeder: `ontology/_seed_spec_requirements.py`. Vector index registered
on `:SpecRequirement(embedding)` for semantic recall.

### 16.2 The ontology gap — 16 unmapped tables

13 of the 29 spec tables map cleanly onto the existing 11-`:Concept`
agent-facing ontology. **16 do not.** These are the unmapped tables —
the gap between the regulator-facing data architecture and the
agent-facing semantic layer:

| Domain | Unmapped tables | Suggested concept |
|---|---|---|
| **D2 Wallet & Ledger** | `wallet.account`, `wallet.ledger_entry`, `wallet.hold` | `Wallet` (or split: `Account`, `LedgerEntry`, `Hold`) |
| **D5 Transactions & Activity** | `activity.bet`, `activity.deposit`, `activity.withdrawal`, `activity.session` | `Activity` (or split: `Bet`, `Deposit`, `Withdrawal`, `Session`) |
| **D6 Responsible Play** | `rg.player_limits`, `rg.self_exclusion`, `rg.affordability_assessment` | `PlayerLimit`, `SelfExclusion`, `AffordabilityAssessment` |
| **D7 Compliance & Audit** | `audit.event_log`, `compliance.dsr` | `AuditEvent`, `DataSubjectRequest` |
| **D8 Reference & Config** | `ref.currencies`, `ref.products`, `ref.operator_contracts`, `ref.feature_flags` | likely keep as config tables, no concept needed |

Recommendation: promote the D2/D5/D6/D7 unmapped tables to `:Concept`
via a deliberate ADR once we know how Tier-3 agents want to query them.
Configuration-only D8 tables stay as `:SpecRequirement` only.

### 16.3 The killer regulator query

> *"Show me your implementation status against every table in §3 of our spec."*

```cypher
MATCH (t:SpecRequirement {kind: 'table'})-[:BELONGS_TO]->(d:SpecRequirement)
WHERE t.workspace = 'responsible-technology'
OPTIONAL MATCH (t)-[:REALIZES]->(c:Concept)
RETURN d.id           AS domain,
       d.name         AS domain_name,
       t.name         AS table_name,
       t.spec_section AS section,
       c.name         AS realised_concept,
       t.summary      AS summary
ORDER BY d.id, t.name;
```

Returns 29 rows — a complete §3 audit table.

> *"Show me how Right-to-Explanation (§6.4) is mechanically realised."*

```cypher
MATCH (p:SpecRequirement {id: 'P4'})
RETURN p.summary;
// Then traverse: limit_event → :Rule → :ReasonCode → :Reference is the
// mechanical realisation, documented in §8 of this doc.
```

### 16.4 Verifying spec coverage from CI

The seeder runs the same six §12.8 verification queries plus a
spec-coverage check:

```cypher
-- Every spec domain must have at least one table
MATCH (d:SpecRequirement {kind: 'domain'})
WHERE NOT (d)<-[:BELONGS_TO]-(:SpecRequirement {kind: 'table'})
RETURN d.id AS empty_domain;
-- Expected: 0 rows

-- Every spec build stage except B1 must depend on something
MATCH (s:SpecRequirement {kind: 'build_stage'})
WHERE s.id <> 'B1' AND NOT (s)-[:DEPENDS_ON]->(:SpecRequirement)
RETURN s.id AS rootless_stage;
-- Expected: 0 rows

-- Every kafka topic must be retrievable by name
MATCH (e:SpecRequirement {kind: 'event_topic'})
WHERE e.props_json IS NULL OR e.embedding IS NULL
RETURN e.id;
-- Expected: 0 rows
```

---

## 17. Build order (Days 0–90, anchored on `architecture.md` §10)

| Days | Milestone |
|---|---|
| 0–7 | Stand up FalkorDB + DragonflyDB; seed 11 `:Concept` + **41** v1 `:Rule` + **41** `:ReasonCode` + **9** `:Reference` from YAML; vector indexes registered for all four labels; §12.8 verification queries return zero rows; CI pipeline green |
| 8–14 | Compile pipeline → cache; evaluator skeleton; first end-to-end Tier-1 hard-limit firing into `credit.limit_event` |
| 15–35 | Tier-2 evaluator full implementation; feature projector subscribed to Postgres LISTEN; shadow-mode for 8 of the Playtech rules |
| 36–60 | Backtest harness; rule-promotion workflow; first 5 rules promoted shadow → active |
| 61–75 | Tier-3 LangGraph Limit-Tuning Agent reading the same graph; `:RuleProposal` round-trip to credit-risk review |
| 76–90 | Latency benchmark (oq-falkordb-rule-latency); pilot launch with first operator |

---

*Updates to this document require an ADR. Material changes to the rule
library require updating both the YAML and this doc — CI will fail if
they diverge.*
