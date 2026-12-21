# 0002: Cloud Run as the runtime, GKE Autopilot as the scale-up path

## Status

Accepted

## Date

2026-12-14

## Context

The system has a Gradio UI, a FastAPI API, an agent runtime, an MCP retrieval service and ingestion jobs. It is used by invited reviewers only, so traffic is low and uneven: at most 100 questions a day under the proposed limits. It still has to show enterprise practice: per-service identity, private connectivity, signed releases, VPC Service Controls and measured SLOs (design blueprint (private), sections 5, 10 and 16; [product brief](../product-brief.md)).

The Claude Agent SDK runs one subprocess per session and keeps state on local disk ([ADR 0001](0001-claude-agent-sdk-vs-langgraph.md)). Nothing has been deployed or measured.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Cloud Run (services and jobs)** | Scales to zero; low idle cost; per-service identity; IAP support; jobs for ingestion; little to operate | Cold starts; ephemeral disk; request timeouts; less control over networking and scheduling |
| **GKE Autopilot** | Service mesh, GPU serving, a Kubernetes standard, finer control of long-lived processes | Higher cost and more operations than a small demo needs |

## Decision

Run all services on **Cloud Run**, with ingestion as **Cloud Run Jobs** triggered by Cloud Scheduler.

- One service account per service. The agent and MCP services are internal only, and Cloud SQL has a private IP only.
- Production ingress is a global external Application Load Balancer with Cloud Armor and IAP. Dev and labs use IAP directly on Cloud Run.
- Minimum instances 0, with a readiness ping every 10 minutes.
- The service that runs the agent starts at **concurrency 1**, with session state held outside the instance.
- Releases are promoted by Cloud Deploy with approval and canary, and Binary Authorization admits only attested images.

**GKE Autopilot** is the scale-up path, and otherwise only an optional comparison exercise.

Concurrency 1 is a conservative choice of ours, not an SDK limit. The [hosting guide](https://code.claude.com/docs/en/agent-sdk/hosting) (checked 2026-12-14) allows several sessions per container when memory permits, and suggests 1 GiB of RAM and 1 CPU per agent as a starting point. Concurrency 1 keeps one user's session files and memory away from another's while isolation is untested.

## Consequences

### Positive

- No cluster to patch, size or secure.
- Little idle compute cost, which suits an invited-reviewer demo.
- Revisions and traffic splitting give rollout and rollback.
- Containers stay portable to GKE, and Docker Compose gives a close local match.

### Negative

- A request that meets no warm instance pays the cold start, including the agent subprocess.
- Session state has to be stored externally and rebuilt when an instance is replaced.
- With concurrency 1, each simultaneous run needs its own instance, so the maximum instance count caps both load and cost.
- Claude calls leave Google Cloud for `api.anthropic.com` ([ADR 0004](0004-claude-provider-vertex-vs-anthropic-api.md)), so the agent service needs outbound internet access even though its ingress is internal.
- Always-on parts remain: the load balancer and Cloud SQL cost money when no one is using the service. The design blueprint (private) estimates $60 to $100 a month for production and paused dev **[Confirm]** with the pricing calculator.

### Risks

- **Latency target.** Cold starts may break the target of 95% of standard runs under 30 seconds. The ping does not guarantee a warm instance **[Confirm]**. Fallback: minimum instances 1, at extra cost.
- **Streaming.** Server-sent events may be cut by load balancer or service timeouts. Mitigation: test timeouts and cancellation end to end, and make submissions idempotent.
- **Egress design.** If all egress is routed through the VPC, reaching Anthropic may need Cloud NAT or similar, which adds cost **[Confirm]**.
- **Instance loss during a run.** Mitigation: mark the run as interrupted and let a retry with the same idempotency key resume without duplicates.

## Evidence (fill in later)

- p95 latency for 20 standard questions on a warm service.
- Cold-start latency, recorded with and without the ping.
- Peak memory and CPU per agent session.
- SSE behaviour through the load balancer, including cancellation.
- History and idempotent retry after an instance is replaced.
- Actual monthly cost against the estimate.
- Rollback by traffic shift.

## Revisit when

- Measured latency misses the target and minimum instances would not fix it at acceptable cost.
- The number of services grows enough to need a service mesh.
- A model or reranker has to be served on GPUs.
- Kubernetes becomes a required standard.
- Sessions need long-lived, sticky processes that Cloud Run cannot provide.
- Sustained load makes GKE cheaper than the instances needed at concurrency 1.
