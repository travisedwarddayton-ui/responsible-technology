---
spec_id: P2-14
gap_section: "§4.1 single-instance topology / OC-3 99.99% SLA"
priority: P2
item_type: infra_change
affected_files: []   # all out of repo (terraform / ops)
affected_tests: []
blocked_by: []
---

# P2-14 — AWS hosting topology (two-container split, multi-AZ)

## Problem

The current deployment is `docker-compose` — single Postgres, single
FastAPI, single FalkorDB. This:
- Cannot honor a 99.99% SLA (architectural).
- Has no path to zero-downtime deploy.
- DB and app contend for compute; vLLM (when colocated) blocks app deploys.

The earlier hosting conversation landed on a two-container split (app
+ vLLM) + RDS for Postgres + EFS or S3 for model weights + ALB +
multi-AZ. This spec is the formal version for the eventual rollout.

## Routing

`item_type: infra_change` — Terraform / IAM / DNS / certs / cost are
all human-decision domains with shared-state blast radius. The graph
routes to `human_review_node`. This spec gives the human reviewer an
implementation contour, not a draft PR.

## Topology

```
Internet
  │
  ALB (multi-AZ, SSL termination, Cognito JWT verifier)
  │
  ┌─────────────────┬─────────────────┐
  │                 │                 │
  ECS service A    ECS service B    ECS service C
  (FastAPI app)    (FastAPI app)    (FastAPI app)
  Fargate          Fargate          Fargate
  │                 │                 │
  └─────────────────┴─────────────────┘
            │
  ┌─────────┴──────────┐
  │                    │
  RDS Postgres        ECS GPU node
  Multi-AZ            (vLLM Qwen3-Coder-30B-AWQ)
  Replica auto-       g5.xlarge (A10G 24GB)
  failover            stopped-when-idle policy
                      EBS-backed model weights
                      pulled from S3 at boot
  │
  ElastiCache Redis / Dragonfly
  Multi-AZ for feature cache + pub/sub
  │
  FalkorDB
  EC2 (or replace with Memgraph/Neo4j RDS) —
  smallest production-viable footprint
```

## Phased rollout

1. **Phase A — RDS migration.** Move Postgres off the docker-compose
   Postgres container to RDS Multi-AZ. App still single-instance.
   Quick win for durability; no architectural change to the app.
2. **Phase B — App horizontal.** Containerise the FastAPI app for
   Fargate; ALB in front; multi-AZ ECS service. App becomes
   horizontally scalable.
3. **Phase C — vLLM separation.** Run vLLM on its own GPU node
   (g5.xlarge with stop-when-idle); pull weights from S3 at boot;
   app talks to it via VPC-internal endpoint.
4. **Phase D — Cache + graph.** ElastiCache for Dragonfly; decision
   on FalkorDB-on-EC2 vs swap.

Each phase is independently revertable.

## Acceptance criteria

For the human reviewer:

1. RDS Multi-AZ: failover tested, observed RTO < 60s.
2. ALB has automated cert renewal (ACM).
3. Cognito (or equivalent JWT verifier) gates `/v1/*` — no anonymous calls.
4. Audit logs (CloudTrail + audit.event_log) cover all admin actions.
5. Infrastructure-as-code (Terraform) for everything; no console-clicked
   resources.
6. Cost model documented; budget alerts at 80% / 100%.
7. SLA dashboard shows last 90 days uptime; honest measurement before
   marketing claims any number.

## Invariants

- I1. All schema migrations continue to be applied via `_ddl_apply.py`
  — no manual DBA on RDS.
- I2. Audit chain export to S3 Object Lock (P1-7) extends to the RDS
  audit.daily_anchor rows without change.
- I3. Existing operator integrations continue to work (binding tokens,
  webhooks).

## Tests

Out of scope for repo unit tests. Staging environment + load-test
campaign.

## Rollback

Each phase has an explicit rollback plan in its own ticket; phased so
no single change is irreversible.

## Risks

- **R1.** Cost balloons if right-sizing is wrong. Use stop-when-idle
  for the GPU node; start with the smallest viable RDS instance class
  and observe.
- **R2.** RDS migration cutover is the highest-risk single step.
  Use logical replication + dual-write window + cutover.
- **R3.** Multi-AZ doesn't help with software bugs that corrupt data;
  S3 daily anchor + per-row audit chain are the durable witness.
