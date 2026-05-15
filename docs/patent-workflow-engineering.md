# Patent Workflow — Engineering Analysis

**Subject:** US 12,573,261 B2 (Negussie & Ianuzzi, RT Capital Partners)
**Document owner:** Travis Dayton (architect)
**Last revision:** 2026-05-15
**Companion docs:** `architecture.md` v0.4, `ontology-driven-architecture.md` v0.1, `decisions.md` (ADRs 1-17)

This document is the engineering teardown of the patent's workflow — every step, its contract, its failure modes, its concurrency posture, its measured (or budgeted) latency, and the code that implements it. The patent's claim text is not in our corpus; the workflow below is reconstructed from the SWATS briefing's 7-step decision flow, the VM engagement brief, and the architecture doc, all written by RT Capital to operationalise the patent.

## Document conventions

Each step is documented with the same nine sections so a reader can audit any single step without re-reading the whole document:

| Section | What it answers |
|---|---|
| Purpose | Why this step exists. One sentence. |
| Contract | Inputs, outputs, preconditions, postconditions. |
| Implementation | Where it lives in code, what it actually does. |
| Latency | Budget + observed. |
| Failure modes | Every distinct way it can fail and what we do. |
| Concurrency | Behaviour under simultaneous invocations. |
| Consistency | What ordering guarantees callers can rely on. |
| Observability | How an operator confirms it ran. |
| Trade-offs | What we considered, what we rejected, why. |

**Status tags** used throughout:

- **`shipped`** — runs in the live image, gated by `make docker-test` (218/218).
- **`scoped`** — design fixed, not yet implemented.
- **`design`** — engineering decisions captured, not yet final.

---

## Phase A — One-time setup (the prerequisites)

The patent's load-bearing claim is "one wallet across many operators." Three things have to be true before any drawdown can happen.

### A1 — Identity verification + person mint    `shipped`

**Purpose.** Convert "a human who claims to be X" into "a stable, KYC-attested `person_id` we can hang every downstream decision off."

**Contract.**

- **Inputs.** Legal name, DOB, address, government ID image, biometric/liveness. Submitted via i2c's KYC orchestration (Onfido / Jumio / Veriff — i2c picks the vendor per market).
- **Outputs.** A single `identity.person` row with `person_id` (UUID), `kyc_status='verified'`, `kyc_tier`, `national_id_hash`, `country_of_residence`, `jurisdiction_code`. Plus a provisioned `vm_person_<uuid_hex>` database (ADR-017).
- **Preconditions.** The subject is a real human, of age in their jurisdiction, not on the sanctions / PEP / national self-exclusion lists.
- **Postconditions.** `person_id` is durable. It survives card replacement, operator changes, address changes. Crypto-shredding is the only deletion path (`forget_person.py`).

**Implementation.** i2c does the vendor orchestration (we don't touch PCI / biometric data). They webhook us with the result; we MERGE into `identity.person`. `scripts/provision_person.py` then opens a per-person Postgres database and seeds the lawful-basis catalogue + schema. `vm.db.registry.register_person` writes the `platform.person_registry` row that the `PersonRouter` consults on every request.

**Latency.** Cold path. ~30s end-to-end including manual review fallback. Not on the hot path.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| KYC vendor rejects | i2c webhook payload | Don't mint; surface to operator portal for manual review |
| Vendor times out | i2c webhook payload | Don't mint; retry queue |
| PEP / sanctions hit | Vendor signal | Don't mint; route to compliance |
| Duplicate person (same `national_id_hash`) | Unique index on `identity.person.national_id_hash` | Reject the new mint; surface existing `person_id` |
| Re-mint after `forget_person` | `vm.db.registry.register_person` raises `ValueError("previously forgotten")` | The right-to-delete contract is terminal — a new person_id must be issued |

**Concurrency.** Two concurrent KYC submissions for the same human race on the `national_id_hash` unique index; one wins, the other gets `UniqueViolation` and surfaces "already onboarded with operator X." The race is at most one round-trip wide because i2c serialises vendor calls per applicant.

**Consistency.** Strong — the registry insert + database CREATE + migration apply are an idempotent script. Registry-row-without-database is recoverable (`provision_person.py` is idempotent); database-without-registry-row cannot happen because the registry insert commits first.

**Observability.** `audit.event_log` row at `actor_type='kyc-vendor'`, `action='IDENTITY_VERIFIED'`. The `platform.person_registry.provisioned_at` timestamp is the canonical "we know about this person from here forward."

**Trade-offs.**

- *Person-keyed UUID vs operator-supplied identifier.* Operator-supplied identifiers (player_id from DraftKings, etc.) would couple our `person_id` to one operator's namespace and break the portability claim. UUID accepted; the operator's identifier rides on `platform.binding.operator_player_id`.
- *In-house KYC vs i2c orchestration.* In-house pulls us into PCI/biometric scope and triples the compliance burden. Sightline precedent + i2c maturity → outsource.

---

### A2 — Portable credential issuance (i2c card)    `shipped`

**Purpose.** Issue **one** payment credential that physically routes every operator's auth through i2c so we get the chance to decide. This is the patent's "portable credential" claim.

**Contract.**

- **Inputs.** A verified `person_id`.
- **Outputs.** An i2c-issued Visa/Mastercard, identified to us by `card_token` (an i2c-internal reference, stored in `platform.i2c_card`).
- **Preconditions.** Person exists in `identity.person` and is `kyc_status='verified'`.
- **Postconditions.** Every charge attempt against this card on any onboarded operator will route through i2c, which will call our `/webhooks/i2c/decision`. One card per person — adding a second card would create a routing ambiguity at i2c.

**Implementation.** i2c is the issuer-processor (`vm-substrate-i2c-issuer-processor`). They mint the card via Cross River Bank as BIN sponsor. Their webhook gives us back a `card_token`; we `INSERT INTO platform.i2c_card (card_token, person_id, status='active')`. We do **not** store PAN, CVV, expiry — i2c holds those (we stay out of PCI DSS scope).

**Latency.** Cold path. Card issuance is minutes to hours depending on whether physical mailing is involved.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| i2c card-issuance failure | i2c webhook payload | Retry queue; surface to operator |
| Card already issued for this `person_id` | Application-level check before requesting issuance | Return existing card_token (idempotent) |
| Card-token collision (i2c bug) | `PRIMARY KEY (card_token)` violation | Hard error; manual reconciliation with i2c |
| Card revocation (lost / stolen / fraud) | Operator action via `revoke` endpoint | `UPDATE platform.i2c_card SET status='revoked', revoked_at=now()`; future auths short-circuit to `CARD_REVOKED` |

**Concurrency.** Issuance is serialised per person at the i2c side. Our INSERT is the durable record — re-running is idempotent because i2c's `card_token` is stable.

**Consistency.** The `(card_token, status, person_id)` triple is the routing source-of-truth. Auth-time resolver (B5) reads it once per request; there is no caching layer between the resolver and the DB.

**Observability.** `audit.event_log` row at `action='CARD_ISSUED'`. `platform.i2c_card.issued_at` for forensics. The dimension that matters is `count(*) WHERE person_id = X AND status='active' = 1` — anything else is a routing bug.

**Trade-offs.**

- *One card per person vs one card per operator.* Per-operator cards would break the cross-operator credit-aggregation claim (the patent's novelty). Locked-in at one card per person.
- *Physical vs virtual.* Virtual-only is cheaper and instant; physical is required for in-person casino use. v1 ships both; deployment env decides per operator.

---

### A3 — Operator onboarding    `shipped`

**Purpose.** Register a gambling operator so their merchant_id is recognised by the decision webhook and so we can route outbound RG signals back to them (Phase D, scoped).

**Contract.**

- **Inputs.** Operator legal name, type (sportsbook/casino/...), jurisdiction, i2c merchant_id (their identifier in i2c's network), their webhook URL, allowed_products, per_operator_limit.
- **Outputs.** `platform.operator` row with `operator_id` (UUID), `status='live'` once contracts + technical onboarding are complete.
- **Preconditions.** Operator has a licence in at least one US gaming jurisdiction (NJDGE/NGCB/MGCB/...). We don't onboard unlicensed operators — patent enforceability depends on staying inside regulated venues.
- **Postconditions.** A request from i2c carrying this operator's `i2c_merchant_id` resolves to this `operator_id` (Phase B3). Outbound webhooks (Phase D) will use this operator's `webhook_url` and `webhook_secret_id`.

**Implementation.** Manual SQL `INSERT INTO platform.operator (...)` during onboarding (no admin UI yet). Migration 005 added the `i2c_merchant_id text UNIQUE` column.

**Latency.** Cold path. Operator onboarding is weeks of commercial + technical work; the row insert is the final step.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Duplicate `i2c_merchant_id` | `UNIQUE` constraint | Hard error; operator already onboarded |
| Unknown jurisdiction code | FK to `ref.jurisdictions` (when seeded) | Surface to ops |
| Webhook URL unreachable | Outbound delivery failure (Phase D) | Dead-letter queue + alert; operator marked `suspended` after N failures |

**Concurrency.** Single-writer (ops team) at the moment. When admin UI lands (gap inventory), needs row-level locking on `(jurisdiction_code, operator_name)` to prevent duplicate-onboarding races.

**Consistency.** The `i2c_merchant_id → operator_id` map is the routing key for every inbound auth. It has to be present BEFORE i2c routes the first transaction; ops has to coordinate the timing.

**Observability.** `platform.operator.status` is the truth. `audit.event_log` row at `action='OPERATOR_ONBOARDED'`. Number-of-distinct-operators-with-status='live' is a dashboard metric.

**Trade-offs.**

- *Manual onboarding vs self-serve API.* Self-serve would expose `POST /v1/admin/operators` — a future commit. Manual today because the contractual work is the binding constraint, not the API.
- *Per-operator API key vs HMAC-shared-secret.* HMAC is what i2c uses (Phase B0). Inbound is the security boundary; outbound (Phase D) will use a per-operator signing secret stored in vault.

---

### A4 — Binding creation    `shipped`

**Purpose.** Wire a verified person to a specific operator — what gives the operator the right to charge against the person's card and what gives that operator-scoped behaviour (per-operator limit, allowed products).

**Contract.**

- **Inputs.** `person_id`, `operator_id`, `operator_player_id` (the operator's internal id for the player), per-operator policy overlay (per_operator_limit, allowed_products).
- **Outputs.** `platform.binding` row with `binding_id` (UUID), `binding_token_hash` (the hash of the JWT issued to the operator), `scopes` (array — what the operator can do).
- **Preconditions.** Person exists, is verified, has an active card. Operator exists, is `status='live'`. Person's `jurisdiction_code` is compatible with the operator's licence.
- **Postconditions.** Auth requests from this operator on this person's card resolve to this binding (Phase B3). Outbound RG webhooks to this operator carry events relating to this person.

**Implementation.** Done by `POST /v1/operators/{id}/bindings` (scoped, not built) or manual SQL today. JWT is issued by `vm.service.auth`; the hash (not the JWT) is stored.

**Latency.** Cold path. Done at player-operator onboarding (e.g. signing up on DraftKings).

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Person already bound to this operator | `UNIQUE (operator_id, operator_player_id)` constraint | Idempotent — return existing binding_id |
| Jurisdiction mismatch (player in NV, operator licensed only in NJ) | Application check | Reject; surface to operator |
| Self-excluded person attempting binding | Read `rg.*` (Phase 4 scoped) | Reject; log to `audit.event_log` |

**Concurrency.** Application-level: the binding insert is serialisable on `(operator_id, operator_player_id)`. Multiple concurrent attempts collapse to one via the unique constraint.

**Consistency.** Strong — `platform.binding` is the single source of truth. The auth-time resolver (Phase B3) does `WHERE status='active' ORDER BY bound_at DESC LIMIT 1` to handle the (legal) case of a binding being revoked and re-issued.

**Observability.** `platform.binding.status` is the dimension. `audit.event_log` rows at `action='BINDING_CREATED'` / `'BINDING_REVOKED'`. The `platform.binding.last_used_at` timestamp answers "is this binding live?".

**Trade-offs.**

- *Storing JWT vs hash.* Hash protects against database-leak compromise of operator credentials. Same posture as password hashing.
- *One binding per (person, operator) vs many.* The UNIQUE constraint enforces one. Re-binding (e.g. after revocation) requires `status='revoked'` first; the resolver picks the most-recent `active` row.

---

## Phase B — The hot path (per-decision synchronous flow)

This is where the patent's "real-time credit control" claim lives. i2c calls `POST /webhooks/i2c/decision` on every auth attempt; we have ≤50ms inside our budget to return a decision before i2c's auth window closes.

**Topology of the hot path** (from `src/vm/service/routers/i2c.py:decide`):

```
Request arrives
   ↓
B0  HMAC signature verify              [~1ms,  vm_platform read]
   ↓
B1  Idempotency check                  [~2ms,  vm_platform read]
   ↓
B2  Request normalisation (Pydantic)   [<1ms,  in-process]
   ↓
B3  Jurisdiction + binding resolve     [~3ms,  vm_platform reads]
   ↓
B4  PersonRouter scope                 [<1ms,  in-process cache]
   ↓                        ←─── enters scoped_dsn(vm_person_<uuid>)
B5  Facility read                      [~2ms,  vm_person read]
   ↓
B6  Rule-set materialisation           [<1ms,  in-process cache]
   ↓
B7  Tier-1 hard-limit sweep            [~1ms]
B8  Tier-2 declarative rule sweep      [~10ms — the bulk of the budget]
B9  Winner resolution                  [<1ms]
   ↓
B10 Decision commit (write side)       [~5ms,  vm_person write]
B11 Audit ride-along                   [~3ms,  vm_platform write]
   ↓                        ←─── exits scoped_dsn
B12 Response (response_model)          [<1ms]

Total budget: 50ms.  Observed in single-container test: ~5-15ms typical, 25ms p99.
```

### B0 — HMAC signature verification    `shipped`

**Purpose.** Reject every request that didn't come from i2c (or that i2c sent more than 5 minutes ago) before it costs us any database work.

**Contract.**

- **Inputs.** Raw request body (bytes), `X-i2c-Timestamp` header, `X-i2c-Signature` header.
- **Outputs.** On success: the `secret_id` of the HMAC key that validated (for audit forensics). On failure: `SignatureError(kind=...)` — one of `MISSING_HEADERS`, `MALFORMED_HEADER`, `STALE_TIMESTAMP`, `SIGNATURE_MISMATCH`, `NO_ACTIVE_SECRET`.
- **Preconditions.** `platform.i2c_webhook_secret` has at least one row with `status='active'`.
- **Postconditions.** A successful verify means the request body was signed by holder of an active or in-grace secret at most `REPLAY_WINDOW_S=300` seconds ago. The body bytes are byte-identical to what was signed.

**Implementation.** `src/vm/service/i2c/signing.py:verify` (lines 96-150). Constant-time comparison (`hmac.compare_digest`). The signed payload is `f"{timestamp}\n{body_bytes}"` — timestamp is INSIDE the HMAC, so replaying with a different timestamp breaks the signature.

**Latency.** Budget 1ms; observed <1ms for the HMAC operation itself + ~1ms for the secret table read. Single SELECT (with the partial unique index on `status='active'`).

**Failure modes.** Each maps to a discrete `SignatureFailure` value that lands in `audit.i2c_webhook.signature_failure`:

| Failure | Code | HTTP | Notes |
|---|---|---|---|
| Either header absent | `missing` | 401 | Forensics: probably misconfigured caller |
| Non-integer timestamp | `malformed` | 401 | Header tampering or bug |
| Signature not `sha256=<64 hex>` | `malformed` | 401 | Forensics: protocol mismatch |
| Uppercase hex | `malformed` | 401 | Strict-lowercase by design (defence in depth) |
| `\|timestamp - now\| > 300s` | `stale` | 401 | Replay defence + clock skew tolerance |
| No active or in-grace secret | `no_secret` | 401 | Config bug; alert immediately |
| HMAC mismatch | `mismatch` | 401 | Body tampering OR retired-key request OR attacker |

Every 401 lands an audit row (so an attacker can't probe `auth_request_id` without leaving a trail).

**Concurrency.** Stateless. The secret-table read is the only DB hit; under contention, Postgres handles it via the index. No locks.

**Consistency.** The secret cache is read-through (no in-process cache); rotation is a database transaction (`UPDATE ... SET status='retired', retired_at=now()`) + a new INSERT. In-flight requests signed with the just-retired key continue to verify for `ROTATION_GRACE_S=300` seconds.

**Observability.** Every attempt → one row in `audit.i2c_webhook` with `signature_verified` boolean and `signature_failure` discriminator. Dashboards: `count(*) WHERE signature_verified=false GROUP BY signature_failure, time-bucket(1m)`.

**Trade-offs.**

- *HMAC vs mTLS.* mTLS pushes the trust to TLS termination (LB or container ingress) and complicates rotation. HMAC keeps trust at the application layer where the audit row can record key id.
- *Replay window of 300s.* Too short and clock skew causes false rejections; too long and replay risk grows. 300s matches Stripe / GitHub conventions.
- *Strict lowercase hex.* Forgiving uppercase would silently normalise a malformed request — exactly the leniency that hides integration bugs. Fail closed.

---

### B1 — Idempotency check    `shipped`

**Purpose.** When i2c retries an auth on transient network failure, return the same decision the first attempt produced. Cannot double-decide the same `auth_request_id` (would cause double-debit, double-audit-row, and operator confusion).

**Contract.**

- **Inputs.** `auth_request_id` (i2c's unique identifier for this auth attempt).
- **Outputs.** Either `None` (fresh request, proceed) or a fully-formed `AuthResponse` reconstructed from the prior decision.
- **Preconditions.** Caller has already verified the signature. (Doing this BEFORE sig-verify would let an attacker probe known auth_request_ids — the order matters.)
- **Postconditions.** If a prior `audit.i2c_webhook` row exists for this `auth_request_id` with a non-null `decision`, that decision is returned. Replay rows carry `replayed=true` so operator logs distinguish retries from fresh decisions.

**Implementation.** `src/vm/service/routers/i2c.py:_replay_prior_decision`. Single SELECT against `vm_platform.audit.i2c_webhook` (PRIMARY KEY on `auth_request_id`).

**Latency.** Budget 2ms; observed ~1ms (PK lookup).

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Prior row exists with `signature_verified=false` | We never wrote a decision → row.decision is NULL | Return None (fresh request — but wait, then we'd re-process. Actually: we DO re-process. This is intentional: a sig-failed prior attempt is not authoritative.) |
| Prior row exists with decision set | We re-decided already | Return reconstructed response with `replayed=true` |
| DB read fails | Connection error | Propagate; the request returns 5xx — i2c will retry, which hits idempotency again |

**Concurrency.** This is the load-bearing concurrency primitive. Two retries of the same `auth_request_id` arrive simultaneously:

1. Both pass sig-verify.
2. Both query the table. Neither finds a row.
3. Both proceed to decide.
4. Both attempt to INSERT into `audit.i2c_webhook` at the end. One wins via `ON CONFLICT (auth_request_id) DO NOTHING RETURNING`.
5. The loser sees the `RETURNING` is empty, knows it lost, and... currently still returns its own decision.

This is a real bug. Two concurrent retries can produce two different `vm_decision_id`s (writes to `credit.limit_event`), only one of which is reflected in `audit.i2c_webhook`. The audit ledger stays consistent; the per-person DB does not. Mitigation: i2c's network rarely sends two retries within microseconds — but it can happen. **Recommended fix (future commit):** wrap the whole decision in a serialised `INSERT INTO audit.i2c_webhook ... ON CONFLICT ... RETURNING xmin` and bail if not the inserter. Tracked as TODO; documented here so it's not a hidden surprise.

**Consistency.** Within a single auth_request_id: strong (PK enforces it). Across auth_request_ids: independent.

**Observability.** Replay events are detectable via `audit.i2c_webhook.auth_request_id LIKE 'REPLAY:%'` (we synthesise a marker for the replay row so the original PK is preserved).

**Trade-offs.**

- *Idempotency in audit vs in credit ledger.* Audit ledger has the natural key (auth_request_id); credit ledger doesn't (`event_id` is generated). Putting the idempotency primitive in audit means the credit ledger remains unaware — simpler.
- *Idempotency window.* PK is forever — no TTL. A retry 24 hours later still replays. Acceptable because auth_request_ids are unique forever in i2c's namespace.

---

### B2 — Request normalisation    `shipped`

**Purpose.** Convert i2c's wire format into our typed domain shape so every downstream step works against a stable schema.

**Contract.**

- **Inputs.** Raw JSON body.
- **Outputs.** `AuthRequest` Pydantic model (`src/vm/service/i2c/types.py`).
- **Preconditions.** FastAPI has parsed the JSON; pydantic-2 has run `model_validate`.
- **Postconditions.** Every field is the right type, in range. `amount_minor >= 1`. `auth_request_id` has no whitespace. Currency is `USD` (v1 single-currency).

**Implementation.** Pydantic `BaseModel` with `field_validator`s.

**Latency.** <1ms. Pydantic-2's Rust core is fast.

**Failure modes.** Pydantic validation error → FastAPI returns 422. We do NOT audit these because we never got past signature verification semantically (Pydantic runs first via FastAPI's request-parsing pipeline... actually wait — FastAPI parses BEFORE our route handler runs, so we DON'T have the request body available for sig verification if Pydantic fails. **This is a real ordering issue.** The current implementation reads `await request.body()` AGAIN inside the handler for sig verification; FastAPI's framework-level Pydantic parsing has already validated. Net effect: a malformed body returns 422 without an audit row. Documented; future commit may move sig-verify to a middleware layer to capture all failures.

**Concurrency.** Stateless.

**Consistency.** N/A.

**Observability.** FastAPI exception handler logs 422s; no audit row.

**Trade-offs.**

- *Pydantic vs hand-rolled.* Pydantic gets us field-level validation, JSON-Schema, OpenAPI generation for free. The cost is the 422-without-audit-row quirk above. Accepted.

---

### B3 — Jurisdiction + binding resolve    `shipped`

**Purpose.** Convert `(card_token, i2c_merchant_id)` into `(person_id, operator_id, binding_id)`. Five distinct failure modes, each mapped to a specific reason code.

**Contract.**

- **Inputs.** `card_token`, `i2c_merchant_id`.
- **Outputs.** Either `ResolutionResult(ok=True, person_id=..., operator_id=..., binding_id=...)` or `ResolutionResult(ok=False, failure=<discriminator>)`.
- **Preconditions.** `platform.i2c_card`, `platform.person_registry`, `platform.operator`, `platform.binding` all live in `vm_platform`.
- **Postconditions.** If `ok=True`, the three IDs are mutually consistent — the card belongs to the person, the person isn't forgotten, the operator is recognised, the binding is active.

**Implementation.** `src/vm/service/i2c/resolver.py:resolve_binding`. Four sequential SELECTs (not a single JOIN — we want WHICH lookup failed to land in audit).

**Latency.** Budget 3ms; observed ~2-4ms across four single-row PK / index lookups.

**Failure modes.** Each maps to an audit `resolution_failure` discriminator and a response `reason_code`:

| Failure | `resolution_failure` | `reason_code` |
|---|---|---|
| card_token absent | `card_unknown` | `CARD_UNKNOWN` |
| card_token revoked | `card_revoked` | `CARD_REVOKED` |
| person forgotten (registry status='deleted') | `person_forgotten` | `PERSON_FORGOTTEN` |
| i2c_merchant_id unrecognised | `merchant_unknown` | `MERCHANT_UNKNOWN` |
| No active binding for (person, operator) | `no_binding` | `BINDING_REVOKED` |

Every failure returns HTTP 200 with `decision="DECLINE"` — i2c needs a decision, not a 404. The audit row captures the discriminator.

**Concurrency.** Read-only. No locks. A concurrent `forget_person` could race the resolver: registry flips to 'deleted' between the resolver's check and the rest of the request. PersonRouter (B4) re-checks; the worst case is one stale request decided against the just-forgotten person's DB before the DROP DATABASE.

**Consistency.** Read-committed. The four SELECTs run in the same transaction (one psycopg connection), so they see a single consistent snapshot of `vm_platform`.

**Observability.** Every request: one row in `audit.i2c_webhook` carrying the four IDs (or NULLs + a `resolution_failure` discriminator).

**Trade-offs.**

- *Four sequential SELECTs vs single JOIN.* JOIN is faster (~1ms total) but loses the failure-mode discriminator. Four SELECTs gives the audit row a clean answer to "which step rejected this auth." Sequence ordering matters: card → person → operator → binding. Operator lookup BEFORE binding lookup so we can distinguish "we don't know your merchant" from "your binding is revoked."
- *Resolver in vm_platform vs per-person.* Has to be `vm_platform` — by construction it routes BETWEEN persons.

---

### B4 — DB scope resolution (PersonRouter)    `shipped`

**Purpose.** Map a `(concept_name, person_id)` pair to a Postgres connection scoped to the right database (per-person for person-scoped concepts; `vm_platform` for platform-scoped concepts). This is ADR-017's enforcement mechanism.

**Contract.**

- **Inputs.** `concept_name='CreditFacility'`, `person_id` from B3.
- **Outputs.** A dbname string (e.g. `vm_person_<32_hex>`). Caller wraps subsequent reads/writes in `scoped_dsn(person_dsn)`.
- **Preconditions.** The `:Concept` exists in FalkorDB with `scope='person'` and `mappings.rt-i2c-postgres.database='vm_person_${person_id}'`. The person is active in `platform.person_registry`.
- **Postconditions.** Subsequent `cursor()` calls inside `scoped_dsn(...)` target the per-person DB. The router refuses if the person was forgotten — defence-in-depth on top of B3's check.

**Implementation.** `src/vm/router/person_router.py:PersonRouter.dbname_for`. In-process concept cache (small, ~11 entries, never invalidated except by explicit `reload`). Bounded LRU connection pool keyed by dbname.

**Latency.** Budget <1ms. Cached concept lookup is dict access. Connection acquire from the LRU pool is constant-time. First-ever request opens a fresh psycopg connection (~5ms one-time cost).

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Unknown concept | FalkorDB returns 0 rows | `RoutingError` → 200 DECLINE (PERSON_FORGOTTEN — defensive fallback) |
| `scope` not in `{person, platform}` | Validation | `RoutingError`; ontology bug |
| Person-scoped without person_id | Caller bug | `RoutingError` |
| Person forgotten (between B3 and B4) | `get_person_dbname` returns None | `RoutingError` → 200 DECLINE (PERSON_FORGOTTEN) |
| LRU pool full + opening new conn fails | psycopg error | Propagated; the request 5xxs |

**Concurrency.** Pool access guarded by `threading.RLock`. LRU eviction closes idle connections. Under uvicorn's worker model, each worker has its own router (singleton-per-process); there is no cross-worker contention.

**Consistency.** The concept cache reads FalkorDB once; if the concept is re-seeded with a different scope, the cache returns stale data until `invalidate_concept_cache()` is called (which the `/v1/admin/rules/reload` endpoint does). The registry lookup is fresh on every request — no caching.

**Observability.** Log line per connection open + per eviction. The LRU pool size is bounded by `max_open_dbnames=32`; in production this is the active-concurrent-person watermark.

**Trade-offs.**

- *In-process concept cache vs request-time fetch.* Concepts change only on rule deploy. Caching saves ~3ms per request. Trade-off: cache invalidation on rule reload (handled by hot-reload endpoint).
- *LRU vs unbounded pool.* Unbounded would explode TCP / Postgres backend count under burst. LRU caps it. Eviction adds tiny variance to p99 latency for cold persons.
- *Threaded lock vs async lock.* Application is sync FastAPI for v1. Async would force the whole stack onto psycopg-pool; deferred until profiling forces it.

---

### B5 — Facility read    `shipped`

**Purpose.** Pull the active `credit.facility` for this person from inside the per-person DB scope.

**Contract.**

- **Inputs.** `person_id`. (Inside `scoped_dsn(vm_person_<uuid>)`.)
- **Outputs.** A dict carrying `facility_id`, `current_limit`, `available_credit`, `outstanding_balance`, `utilisation_pct`, `affordability_score`, `status`, `currency`.
- **Preconditions.** The per-person DB has been provisioned (commit 8) with the baseline schema (so `credit.facility` exists) and has at least one row.
- **Postconditions.** The facility is the most-recently-originated active one for this person. `status NOT IN ('closed')`.

**Implementation.** `src/vm/service/routers/i2c.py:_read_facility`. Single SELECT with `ORDER BY originated_at DESC LIMIT 1`.

**Latency.** Budget 2ms; observed ~1-2ms (single-row indexed read inside a freshly-opened or LRU-hit connection).

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| No facility row | `cur.fetchone()` is None | 200 DECLINE `FACILITY_NOT_FOUND` |
| Facility frozen | `row['status'] == 'frozen'` | 200 DECLINE `FACILITY_FROZEN` — short-circuit; no rule evaluation needed |
| Multiple active facilities (data corruption) | `LIMIT 1` masks it | Most-recent wins; data quality alert via batch job |
| DB connection lost mid-read | psycopg exception | Propagated; request 5xxs |

**Concurrency.** Read-committed inside the transaction. A concurrent `commit_decision` writes a new `limit_event` and updates `current_limit`; we either see the pre-write or post-write snapshot (never half). Postgres' MVCC handles this.

**Consistency.** The facility row is single-writer per person (decisions are serialised by the FOR UPDATE in `Evaluator.commit`). Read-side sees consistent snapshots.

**Observability.** No discrete audit row — the facility values land in `credit.limit_event.feature_snapshot` if a decision writes. For pure-read AUTHORISE, the read is invisible to the audit log (intentional — no limit change means no audit event).

**Trade-offs.**

- *Hot read from Postgres vs DragonflyDB cache.* DragonflyDB caching of facility row is on the Phase-2 roadmap (architecture.md §5.1). Today: direct Postgres. Acceptable because the per-person DB hot footprint is tiny.
- *LIMIT 1 vs UNIQUE constraint on `(person_id, currency, status='active')`.* The unique constraint exists for `(person_id, currency)` regardless of status; multiple historical facilities can co-exist with `status='closed'`. LIMIT 1 + ORDER BY handles re-issuance correctly.

---

### B6 — Rule-set materialisation    `shipped`

**Purpose.** Supply the LIVE LangGraph with the active rule set + a content-addressed identifier so the REPLAY graph can reconstruct the same decision later.

**Contract.**

- **Inputs.** None (reads the singleton `Evaluator`).
- **Outputs.** State fields `applicable_rules`, `rule_versions_hash`, `compiled_artifact_id`.
- **Preconditions.** The `Evaluator` singleton has been loaded (`load_rules(statuses=("active","shadow"))` returned a non-empty list). FalkorDB is reachable.
- **Postconditions.** `compiled_artifact_id` is content-addressed: same rules → same id, always. This is the byte-identical-replay primitive.

**Implementation.** `src/vm/decisions/live_nodes.py:compile_artifact`. `_canonical_rule_hash` is sha256 over `sorted((rule_id, version, status))` — the status fold catches a shadow→active promotion even when the rule body didn't change.

**Latency.** Budget <1ms. The hash is computed over ~1500 short strings; pure CPU.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Empty rule set | `Evaluator.rules == []` | Hash still computes (empty hash); decision proceeds → AUTHORISE (no rules fire) |
| FalkorDB unreachable at first invocation | psycopg/redis exception during `load_rules` | Module-load fails; container won't start |
| FalkorDB unreachable on `/v1/admin/rules/reload` | psycopg/redis exception | Reload fails, singleton stays at previous rule set — fail-stale, not fail-empty |

**Concurrency.** Read-only over the singleton. `reload_evaluator` swaps the singleton atomically under a lock; in-flight requests see either the old or new rule set, never half.

**Consistency.** The rule set is process-stable until `reload_evaluator()` runs. The `compiled_artifact_id` is the version pin — `credit.limit_event` stores it so a replay weeks later loads the same compiled snapshot.

**Observability.** First request after reload logs the new `compiled_artifact_id`. `credit.limit_event.compiled_artifact_id` is the per-decision record. Steady-state distribution of artifact ids in `credit.limit_event` shows when rule sets changed in production.

**Trade-offs.**

- *Hash over (id, version, status) vs over the compiled bytecode.* Bytecode hash would be tighter (catches DSL-compiler changes), but we don't have a compiled bytecode form yet. Today's hash catches the common drift; tightening it is a future commit when the DSL compiler stabilises.
- *Reload-on-rule-deploy vs hot-watch.* Hot-watch (FalkorDB pub/sub) would auto-reload on any rule change. Today: explicit reload via `/v1/admin/rules/reload`. Avoided complexity until needed.

---

### B7 — Tier-1 hard-limit sweep    `shipped`

**Purpose.** Catch the absolute deal-breakers — facility frozen, self-excluded, over hard cap — before any soft logic runs. Tier 1 always wins over Tier 2 (architecture.md §6 conflict resolution).

**Contract.**

- **Inputs.** `person_id`, facility, `event_ctx` (carries `drawdown.amount`), `jurisdiction`.
- **Outputs.** Zero or more `RuleFiring`s with `tier=1`.
- **Preconditions.** B5 didn't short-circuit (facility exists, not frozen).
- **Postconditions.** If any Tier-1 rule fires with effect in `{block_drawdown, freeze, revoke}`, the decision IS DECLINE — Tier 2 evaluation continues for shadow logging only.

**Implementation.** Inside `Evaluator.decide` (lines 91-141 in `src/vm/evaluator/engine.py`). Walks `self.rules`, filters by `tier=1` and jurisdiction, evaluates each rule's `condition_ast` against the context.

**Latency.** Budget ~1ms. There are ~10-20 Tier-1 rules in v1; each evaluation is a small AST eval.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Rule expression raises | `try/except` in `decide` | Treat the rule as not firing; log warning; data-quality alert |
| Jurisdiction-mismatched rule fires accidentally | `_scope_matches` guard | Caught at design time + tests |
| `eval_expr` divides by zero or null-dereferences | Try/except | Rule treated as not firing; alert |

**Concurrency.** Pure function — same inputs always produce same outputs. Stateless within the Evaluator.

**Consistency.** The rules used for evaluation are pinned at the singleton level (B6). Across requests, the same rule set is in force until reload.

**Observability.** Every firing lands in `Decision.contributing` (the list of `RuleFiring`s). The winner makes it to `credit.limit_event.rule_id`. Non-winners are queryable via `credit.limit_event.contributing_rules` (JSONB).

**Trade-offs.**

- *Hard tier separation vs unified ranking.* Mixing tiers in a single rank would lose the "regulator-mandated cap always wins" guarantee. Hard separation is the patent's "auditable enforcement" claim translated to code.

---

### B8 — Tier-2 declarative rule sweep    `shipped`

**Purpose.** Evaluate the soft / declarative rules — responsible-gambling features, affordability, behavioural patterns. This is where most of the policy-as-code lives.

**Contract.** Same shape as B7, `tier=2` instead.

**Implementation.** Same `Evaluator.decide` loop. ~1,500 Tier-2 rules in v1 (50 states × ~30 rules each + federal + core).

**Latency.** Budget 10ms — the bulk of the in-VM budget. With current Python implementation: ~5-10ms typical, ~15ms p99.

**Failure modes.** Same as B7 (rule-eval exceptions → rule does not fire). Additionally:

| Failure | Detection | Response |
|---|---|---|
| Feature read fails (DragonflyDB unreachable, scoped for v2) | Feature returns None | Rule's predicate likely false → does not fire. Eventually: route to manual review |
| Slow rule pushes latency budget | Total tier-2 sweep > 25ms | Logged + alert; doesn't fail the decision |

**Concurrency.** Same pure-function posture as B7.

**Consistency.** Same as B7.

**Observability.** Shadow firings (rules in `status='shadow'`) land in `credit.rule_shadow_log` so we can dry-run new rules in production without affecting decisions. This is the rule-deploy safety mechanism.

**Trade-offs.**

- *AST eval vs compiled bytecode.* AST eval is ~3x slower than compiled bytecode but lets us hot-deploy rules without a compiler step. Acceptable at v1 volumes; future commit will JIT-compile.
- *All rules every time vs jurisdiction-pre-filtered.* Pre-filtering halves the loop. Done by `_scope_matches` (line 294).

---

### B9 — Winner resolution    `shipped`

**Purpose.** Pick exactly one rule (or zero) as the decision-determining firing, in a way that is total, deterministic, and replay-stable.

**Contract.**

- **Inputs.** List of `RuleFiring`s (mix of tiers).
- **Outputs.** A single `RuleFiring` (the winner) or None.
- **Preconditions.** Any firings the caller provides.
- **Postconditions.** Same inputs → same winner, every time. Replay-stable.

**Implementation.** `src/vm/evaluator/engine.py:_resolve_winner` (line 71). Two-step ordering:

1. Tier 1 ALWAYS wins over Tier 2 if any Tier-1 firing exists.
2. Within the active pool: `max` on `(_restrictiveness(effect), priority, rule_id)` — most-restrictive wins; ties broken by priority; ties on priority broken by `rule_id` lex order.

**Latency.** Negligible — a Python `max` over a list.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| `EFFECT_ORDER` missing a known effect | `_restrictiveness` returns -1 | The effect ranks BELOW everything else — fail safe (less-restrictive in a tie) |
| Two firings tie on all three sort keys | Python `max` returns the first | Can't happen because `rule_id` is unique — lex tiebreak is total |

**Concurrency.** Pure function.

**Consistency.** This is THE consistency primitive of the engine. Given a frozen rule set + frozen feature snapshot + frozen drawdown context, the winner is determined.

**Observability.** Winner lands in `credit.limit_event.rule_id`. The full firing list lands in `credit.limit_event.contributing_rules` — a replay reconstructs the same `_resolve_winner` invocation byte-identically.

**Trade-offs.**

- *Most-restrictive vs lowest-numeric priority.* Most-restrictive is the regulator-defensible choice ("the strictest applicable rule decides"). Lowest-priority alone could let a permissive Tier-1 cap allow a transaction a Tier-2 rule wanted to flag — a real regulatory hazard.
- *Tiebreak by rule_id vs by registration order.* `rule_id` is content-addressed (UUID) but stable across deploys. Registration order would drift on rule re-deploy. Replay stability requires a deploy-invariant tiebreak.

---

### B10 — Decision commit (write side)    `shipped`

**Purpose.** Materialise the decision: `credit.limit_event` row + audit-chain append, in the same transaction. If the rule fires `freeze` / `revoke` / `decrease` etc., also `UPDATE credit.facility`.

**Contract.**

- **Inputs.** `Decision`, `facility_id`, `actor_id`.
- **Outputs.** `{limit_event_id, audit_log_id, mutated: bool}`.
- **Preconditions.** Inside `scoped_dsn(vm_person_<uuid>)`. Decision.winning is not None for mutating effects; shadow-only decisions write `credit.rule_shadow_log` rows instead.
- **Postconditions.** A row exists in `credit.limit_event` with the rule that fired + the feature snapshot + the artifact id (B6's `compiled_artifact_id`). An `audit.event_log` row is appended whose `prev_hash` chains to the previous audit row for this resource. If `mutated`, `credit.facility.current_limit` has the new value.

**Implementation.** `src/vm/evaluator/engine.py:Evaluator.commit` (lines 145-250). In the LangGraph hot path, `vm.decisions.live_nodes.commit_decision` wraps this and patches `rule_versions_hash` + `compiled_artifact_id` onto the just-written row.

**Latency.** Budget 5ms; observed ~3-4ms for the SELECT-FOR-UPDATE + INSERT + UPDATE + audit append.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Facility was deleted between B5 read and B10 lock | FOR UPDATE returns no rows | Raises `ValueError`; request 5xxs; i2c retries → resolves via B3/B5 cleanly |
| Audit chain insert fails | psycopg exception | Whole tx rolls back; no half-written decision; request 5xxs |
| Concurrent commit on same facility | FOR UPDATE serialises | Second commit waits; produces a chained audit-log row |

**Concurrency.** SELECT-FOR-UPDATE on the facility row is the serialisation point. Two i2c requests for the same person at the same instant: both arrive at B10, one acquires the lock, second waits. Both eventually commit; the second sees the first's state.

**Consistency.** Strict serialisable on per-facility writes. Two concurrent authorisations on the same person CAN both AUTHORISE (clean path doesn't write limit_event); the credit ledger is consistent because the drawdown rows are what consume credit (Phase C, scoped).

**Observability.** Every mutating decision: one row in `credit.limit_event`, one in `audit.event_log`. The audit row's `payload` JSONB carries the firing chain so a regulator can reconstruct the why.

**Trade-offs.**

- *Synchronous audit-chain append vs deferred queue.* Deferred = lower latency, weaker durability guarantee. Synchronous = the audit row IS the decision durability primitive (we can't lose the why even if we lose the what). Synchronous wins.
- *Single-statement vs multi-statement transaction.* Multi-statement lets us read the facility, decide, write, and audit in one consistent view. The trade-off is held locks for ~5ms — acceptable at v1 volumes.

---

### B11 — Audit ride-along (vm_platform)    `shipped`

**Purpose.** Land one row per webhook invocation in `vm_platform.audit.i2c_webhook` regardless of decision outcome — sig-failed, resolution-failed, error, or success. This is the proof-of-handling trail i2c and regulators rely on.

**Contract.**

- **Inputs.** Every dimension of the request + the decision.
- **Outputs.** One row in `vm_platform.audit.i2c_webhook` keyed by `auth_request_id`.
- **Preconditions.** None — this fires on every code path, including signature failure.
- **Postconditions.** A regulator asking "did you receive auth request X" gets a yes/no with the full handling trace.

**Implementation.** `src/vm/service/routers/i2c.py:_record_audit`. Bypasses `scoped_dsn` — always targets `vm_platform`.

**Latency.** Budget 3ms; observed ~2ms. Single INSERT with `ON CONFLICT DO NOTHING RETURNING` for idempotency.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| `vm_platform` unreachable | psycopg exception | The decision response still goes out (we already have it); audit logged via warning; data-quality alert |
| Audit insert succeeds but credit-side commit failed (B10) | Possible if B10 raised after B11 | The audit row says "we tried to decide X"; an operator reconciliation job ties audit rows back to limit_event rows |

**Concurrency.** Last-step write. No contention (auth_request_id is unique).

**Consistency.** The audit row's idempotency PK is the same key i2c uses for retries. The audit row IS the idempotency primitive (B1 reads from here).

**Observability.** The whole point. `SELECT * FROM audit.i2c_webhook WHERE auth_request_id = $1` is the regulator query.

**Trade-offs.**

- *Audit in vm_platform vs per-person.* Per-person would let a regulator query for one person's history with no cross-DB joins. But the resolution step happens BEFORE we know which person — so the audit row HAS to land in `vm_platform`. Hybrid: per-person audit lives in `audit.event_log` (already in per-person DB); the i2c-side acknowledgement lives in `vm_platform`.

---

### B12 — Disclosure generation (ECOA notice)    `shipped` (in REPLAY path)

**Purpose.** Generate the regulator-mandated adverse-action notice when a decision was a DECLINE. ECOA Reg B requires the player be told what fact / rule / regulatory citation caused the decline.

**Contract.**

- **Inputs.** `credit.limit_event.event_id` (the decision being explained).
- **Outputs.** A rendered ECOA notice + the citation chain (rule → reason_code → reference → jurisdiction).
- **Preconditions.** A `limit_event` row exists and its audit chain is intact (the `verify_chain_integrity` node refuses to render if the hash chain is broken).
- **Postconditions.** The rendered text is suitable for handing to the operator to surface to the player.

**Implementation.** `POST /v1/decisions/{event_id}/explain` (commit 3) — REPLAY-mode LangGraph. Walks `event → limit_event → :Rule → :ReasonCode → :Reference → :Jurisdiction`. Differential-tests against a legacy Python implementation; disagreement lands in `audit.explain_divergence`.

**Latency.** Cold path — generated on operator demand, not on the hot path. Typical ~100-200ms.

**Failure modes.**

| Failure | Detection | Response |
|---|---|---|
| Event not found | `EventNotFoundError` | 404 |
| Audit chain broken | `verify_chain_integrity` returns False | 422 with break-location payload; no rendered notice (refusing to render on a corrupted chain is a load-bearing trust property) |
| Legacy / new explainer disagree | Differential check writes `audit.explain_divergence`; response surfaces the diff | 200 with `differential.agreed=false` flag |

**Concurrency.** Read-only over historical data. No locks.

**Consistency.** The replay is byte-identical IF the `compiled_artifact_id` was stamped on the decision (B10). Legacy rows (pre-ADR-015) replay in "best-effort, version unknown" mode and are flagged in the response.

**Observability.** Every explain → a `replay_mode` field in the response (`byte-identical` vs `best-effort-version-unknown`). Audit endpoint `GET /v1/audit/limit-event/{id}/explain` is the regulator-shaped alias (ADR-016).

**Trade-offs.**

- *On-demand vs pre-rendered.* On-demand: always fresh, no stale notices when rules update. Pre-rendered: lower latency. On-demand wins because notice text is small and rules can change.
- *LangGraph vs flat Python.* The LangGraph is the trust-contract enforcement vehicle (every step is its own node, auditable, replayable). Flat Python is the differential side, kept until N requests of zero divergence ship.

---

## Phase C — Close-the-loop (i2c → VM transaction.posted)    `scoped`

The auth-time decision (Phase B) returns approve/decline. But the patent claim is about **continuous** real-time credit control — limits raised, lowered, frozen, or revoked in milliseconds as new information arrives. That information arrives via i2c's `transaction.posted` webhook (Phase C) and via async re-underwriting (also Phase C).

**These steps are not yet built.** Below: the engineering contract each MUST satisfy.

### C1 — `transaction.posted` ingestion    `scoped`

**Purpose.** Receive i2c's confirmation that an AUTHORISE'd transaction was actually posted to the card ledger, and turn that into a `credit.drawdown` row + a feature-store update.

**Contract.**

- **Inputs (from i2c).** `transaction_id`, `auth_request_id` (links back to B1), `posted_amount_minor` (may differ from the auth amount — i2c handles partial settles), `posted_at`, status.
- **Outputs.** One row in `credit.drawdown`; one or more updates to feature-store keys (24h spend, weekly loss, etc.).
- **Preconditions.** A matching `audit.i2c_webhook` row for `auth_request_id` with `decision='AUTHORISE'`.
- **Postconditions.** `credit.facility.available_credit` decremented (or restored on reversal). Feature store reflects the new transaction within ≤500ms.

**Failure modes (designed in).**

| Failure | Response |
|---|---|
| `auth_request_id` doesn't match any audit row | Audit + alert; do not write drawdown (refuses to record a posting for an auth we don't recognise) |
| Posted amount > authorised amount | Audit + alert; refuses (impossible per network rules; if i2c sends it, treat as a bug) |
| Duplicate posting (i2c retries) | `transaction_id` UNIQUE — second insert is no-op |
| Feature-store unreachable | Drawdown commits regardless; feature update goes to a retry queue; rule decisions in the meantime use slightly-stale features |

**Concurrency.** Same per-facility serialisation as B10. The drawdown commit and any concurrent auth decision serialise on the facility row.

**Consistency.** The drawdown row + the audit-chain append are co-transactional (same posture as B10). Feature-store consistency is eventually-consistent on the order of 50-500ms.

**Latency.** Not on the player's perceived path. Internal target: <500ms p99 to feature-update completion.

**Observability.** Every `transaction.posted` → one `audit.event_log` row at `action='DRAWDOWN_POSTED'`. The drawdown row carries `auth_request_id` so a regulator can tie post-back to auth.

---

### C2 — Drawdown commit    `scoped` (write side of C1)

**Purpose.** Materialise the actual money movement as far as VM knows it.

**Contract.**

- **Inputs.** From C1.
- **Outputs.** `credit.drawdown(drawdown_id, facility_id, amount, operator_id, bet_id, drawn_at)`. `audit.event_log` append.
- **Preconditions / postconditions.** Same as C1.

**Latency budget.** <50ms — not hot-path-critical.

**Failure modes.** Same as C1, plus:

| Failure | Response |
|---|---|
| `credit.facility.outstanding_balance + amount > current_limit` (over-spend somehow approved) | Hard error; the AUTHORISE was wrong; manual reconciliation |

**Concurrency / consistency.** Same per-facility serialisation as B10.

---

### C3 — Feature store update    `scoped`

**Purpose.** Keep the features that fuel Phase B's rules current. v1 has 7 features in DragonflyDB; the catalogue grows over time.

**Contract.**

- **Inputs.** New drawdown / settle / void event.
- **Outputs.** Updated DragonflyDB keys at `features:<person_id>:<feature_name>`. Each feature has a `freshness_sla` (declared in the Feature catalogue).
- **Preconditions.** DragonflyDB reachable; feature definition exists in the catalogue.
- **Postconditions.** The next Phase B request for this person reads the new feature value.

**Failure modes.**

| Failure | Response |
|---|---|
| DragonflyDB unreachable | Retry queue (bounded); rule decisions use last-known-good values; alert |
| Feature computation panics | Skip that feature; alert; the missing feature is treated as null by rules (designed-for fallback) |
| Catalog-defined `freshness_sla` exceeded | Alert; decisions still proceed with stale feature (with a freshness counter exposed to rules) |

**Concurrency.** Per-feature-per-person serialisation. Cross-feature updates can race; freshness is per-key.

**Consistency.** Eventually consistent target: 50-500ms from posting to feature update. Within that window, decisions use slightly-stale features — acceptable for v1 because the staleness is bounded.

**Latency budget.** Each feature: 5-50ms typical for the update path.

**Observability.** Feature-write metrics per (feature, person). Freshness gauge per feature.

---

### C4 — Continuous re-underwriting stream    `scoped`

**Purpose.** When features cross thresholds without an explicit auth attempt, fire `credit.limit.change_requested` events so limits update before the next auth. This is the patent's "asynchronous re-underwriting" claim.

**Contract.**

- **Inputs.** Stream of `activity.bet.placed`, `activity.deposit.completed`, `activity.event.posted` events (Kafka topic, deferred).
- **Outputs.** `credit.limit.change_requested` events when threshold crossings occur. These get consumed by a rule-fire-without-auth path that runs the same `Evaluator` / LangGraph.
- **Preconditions.** Stream processor (Flink or Kafka Streams — choice deferred).
- **Postconditions.** Within 50-500ms of a feature crossing, the relevant rules have run and (if applicable) `credit.limit_event` rows are written for limit mutations.

**Failure modes.**

| Failure | Response |
|---|---|
| Stream processor lags | Rules eventually fire; alerts on lag > target |
| Threshold-crossing event lost | Reconcile via batch job on `credit.drawdown` history |
| Continuous-re-underwriting fires a rule that the hot-path Evaluator wouldn't fire (drift) | Same `audit.live_divergence` ledger — divergence between paths captured |

**Concurrency.** Stream parallelism keyed by `person_id` (so all events for one person serialise).

**Consistency.** Eventually consistent. The limit mutation IS NOT visible at auth-time until the stream processor has caught up.

**Observability.** Stream lag metric; per-person event-processing latency p99.

---

## Phase D — Cross-operator broadcast    `scoped`

When the central facility's state changes (limit lowered, self-exclusion declared, binding revoked), every bound operator has to learn about it on a synchronous-enough path that they can update their own deny-list caches. This is the patent's "broadcast back to every operator that has a binding" claim.

### D1 — `limit_changed` outbound webhook    `scoped`

**Purpose.** Notify an operator that the central limit (or per-operator allotment) has changed.

**Contract.**

- **Inputs.** `credit.limit_event` row + the set of active bindings for that person.
- **Outputs.** Outbound `POST {operator.webhook_url}/limit_changed` to each operator. Body: `{person_id_for_operator, new_limit, effective_at, reason_code, vm_decision_id}`.
- **Preconditions.** Operator has a valid `webhook_url` and `webhook_secret_id`.
- **Postconditions.** Operator acknowledges (200) within their auth response window. On non-200: retry with exponential backoff; after N failures, dead-letter and alert.

**Failure modes.**

| Failure | Response |
|---|---|
| Operator endpoint 5xxs | Retry queue (1s, 5s, 25s, 2m, 10m) — bounded |
| Operator endpoint 4xxs (rejects our payload) | One audit row per rejection; alert; do NOT retry (operator is asserting they don't want it) |
| Operator endpoint unreachable | Same retry queue |
| Outbound after dead-letter | Operator's local cache is stale; their next auth attempt comes through Phase B which re-evaluates against the current facility — no stale auth approved |

**Concurrency.** Per-binding parallelism. Outbound to N operators in parallel.

**Consistency.** At-least-once delivery. Operators must idempotently apply (we include `vm_decision_id` so they can dedupe).

**Latency.** Target: 95% of operators acknowledge within 1 second of `credit.limit_event` commit.

**Observability.** Per-operator delivery success rate. Per-operator p99 acknowledgement latency. Dead-letter queue depth.

**Trade-offs.**

- *Synchronous broadcast vs operators-poll-pull.* Push gives us low latency at the cost of every operator needing a webhook endpoint. Pull would lose tight latency on limit changes (the patent's "milliseconds" promise). Push wins.
- *HMAC vs operator API key.* Per-operator HMAC secret in `vault` (Phase 6.6 vault module). Same posture as Phase B0 but outbound.

---

### D2 — `self_excluded` outbound webhook    `scoped`

**Purpose.** Notify every operator that the player has self-excluded so the operator can reject future deposits, log them out of active sessions, and remove marketing communications.

**Contract.** Same shape as D1, body carries `self_exclusion_basis`, `effective_at`, `until_at` (may be permanent).

**Failure modes / concurrency / consistency.** Same as D1.

**Special property.** This is the load-bearing welfare signal. Treat as higher-priority than D1 / D3 — runs first on the broadcast fan-out. If an operator's webhook is dead, the player's binding is `status='suspended'` until operator catches up, so deposits via that operator fail.

---

### D3 — `binding_revoked` outbound webhook    `scoped`

**Purpose.** Tell an operator the (person, operator) binding is no longer valid. Either operator-initiated (operator deauths a player) or player-initiated (player removes operator) or VM-initiated (compliance action).

**Contract.** Same shape as D1, body carries `revocation_reason`, `revoked_at`.

**Special property.** Asymmetric — even if the operator never acknowledges, the binding row in `platform.binding` is already `status='revoked'`. The auth-time resolver (B3) refuses future attempts. The webhook is informational.

---

### D4 — Deny-list cache propagation    `scoped`

**Purpose.** Ensure operators' local caches reflect revocations before the next auth attempt routes through Phase B.

**Contract.**

- **Inputs.** D1/D2/D3 webhook deliveries.
- **Outputs.** Operator's local deny-list / suspension cache updated.
- **Preconditions.** Operator has a local cache (architecture.md §6 calls out bloom-filter revocation list for fail-closed under our Redis outage).
- **Postconditions.** Next auth attempt at that operator hits BOTH operator's local check AND our Phase B — defence in depth.

**Failure modes.** Same as D1.

**Concurrency.** Per-operator parallelism.

**Consistency.** Eventually consistent. The patent's "milliseconds" promise depends on this being fast; today's design targets <1s p99.

---

## Cross-cutting invariants

### Trust contract bindings (ADR-015)

The 8 clauses from ADR-015, mapped to where each is enforced:

| Clause | Enforcement point |
|---|---|
| 1. Every :Rule is its own graph node | FalkorDB seeding (commit 6); `:Rule` nodes with edges |
| 2. Checkpointer write in same tx as audit append | `Evaluator.commit` (B10) — single psycopg transaction |
| 3. No LLM inside the decision graph | `vm.decisions.live_nodes` — all deterministic Python |
| 4. Versioned artifacts | `rule_versions_hash` + `compiled_artifact_id` (B6, B10) |
| 5. Differential testing | `audit.live_divergence` runtime (C11) + `audit.explain_divergence` (REPLAY) |
| 6. Compile-time gates | `tests/test_decision_corpus_invariant.py` (C13) + 218-test CI |
| 7. CI-enforced | `make docker-test` red on any divergence |
| 8. PersonRouter-routed | `vm.router.person_router` — every person-scoped query goes through it |

### Latency budgets (per phase)

| Phase | Budget | Observed | Notes |
|---|---|---|---|
| B0 | 1ms | <1ms | HMAC + single SELECT |
| B1 | 2ms | ~1ms | PK lookup |
| B2 | <1ms | <1ms | Pydantic Rust core |
| B3 | 3ms | ~2-4ms | Four sequential indexed reads |
| B4 | <1ms | <1ms | In-process cache + LRU |
| B5 | 2ms | ~1-2ms | Single facility read |
| B6 | <1ms | <1ms | In-process hash |
| B7 | 1ms | <1ms | ~10-20 rule evaluations |
| B8 | 10ms | 5-10ms | ~1500 rule evaluations |
| B9 | <1ms | <1ms | Python max |
| B10 | 5ms | 3-4ms | SELECT-FOR-UPDATE + INSERT + UPDATE |
| B11 | 3ms | ~2ms | Single INSERT |
| **Total** | **50ms** | **5-15ms typical, 25ms p99** | Single-container observed |

### Consistency model

| Layer | Guarantee |
|---|---|
| Within one auth_request_id | Strict serialisable (per-facility FOR UPDATE) |
| Across auth_request_ids on same person | Strict serialisable (same lock) |
| Across persons | Independent (per-person DB) |
| `audit.i2c_webhook` idempotency | PK on `auth_request_id` |
| `credit.limit_event` ordering | `audit.event_log` hash chain |
| Feature store freshness | Eventually consistent ≤500ms (C3, scoped) |
| Outbound operator webhooks | At-least-once with idempotency hint (`vm_decision_id`) |

### Observability surface

Every step writes to ONE of three audit sinks:

| Sink | Scope | Index | Reader |
|---|---|---|---|
| `vm_platform.audit.i2c_webhook` | Per-request | `auth_request_id` (PK) | Operator / regulator |
| `vm_person_<uuid>.audit.event_log` | Per-person | `(resource_type, resource_id, sequence_no)` | Person-scoped explain |
| `vm_person_<uuid>.audit.live_divergence` | Per-decision | `recorded_at DESC` | Engineering — divergence canary |

The hash chain in `audit.event_log` is what makes the REPLAY graph refuse to render on tamper. Verifying the chain end-to-end is a regulator-facing endpoint (`/v1/audit/verify-chain`, scoped).

### Blast radius (cost of changing each phase)

| Phase | Blast radius if changed |
|---|---|
| A1-A4 | Cold path — change requires KYC / operator coordination; no live-traffic impact |
| B0-B2 | Hot path — change requires version-skew handling with i2c |
| B3 | Hot path — every request; routing-correctness invariant |
| B4-B5 | Hot path — connection-pool implications |
| B6-B9 | Hot path AND replay correctness — `compiled_artifact_id` is the version pin |
| B10-B11 | Hot path AND audit correctness; ledger integrity is non-negotiable |
| B12 | Cold path — operator-facing only; bug = regulator visibility issue, not auth-time |
| C1-C4 | Async — staleness goes up under bugs, but decisions stay correct |
| D1-D4 | Eventually consistent — operator-local cache lag, not auth correctness |

---

## What this document does not yet cover

- The Tier-3 agent layer (Phase 2 scope) — 6 lifecycle agents (Limit-Tuning, Risk-Triage, Onboarding-Underwriter, Compliance-Audit, DSR, Operator-Onboarding) per `ontology-driven-architecture.md` §2.
- The 7 SWATS pipeline agents (Portal-feed adapter, Resolver, Rule-evaluator, Self-exclusion, Affordability, Welfare-pre-empts-commerce, Disclosure) — the patent-aligned narrative form.
- The 14 Kafka topics (`activity.bet.placed`, `credit.limit.change_requested`, etc.) — the cross-domain event bus.
- Regulator-query agent (NL → SQL over the audit-chain), Stage 6 scope.

Each is a future commit that expands the "what we own" surface. As implemented surfaces grow, this document grows with them — additions take the same nine-section template so the engineering rigour stays uniform.
