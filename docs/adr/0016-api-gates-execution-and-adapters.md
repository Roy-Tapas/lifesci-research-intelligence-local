# 0016: API gates, run execution while the stream is open, and where the adapters live

## Status

Accepted

## Date

2026-12-20

## Context

Step 5.4 builds `apps/api` from [api.md](../api.md), the [sequence diagrams](../architecture/sequences.md) and the [threat model](../threat-model.md), on the ports of [ADR 0008](0008-ports-and-adapters.md) and the agent service of [ADR 0015](0015-agent-runtime-supervisor-subagents.md). Several details were open: the local identity of [ADR 0005](0005-user-identity-propagation.md), how G6 applies to the baseline, what the agent service is sent, and where a run executes.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Adapters in `apps/api`, gates in `service.py` over the ports** | Matches ADR 0008; gates tested against the real database and a fake agent | Adapter code is in the app, not shared |
| Adapters in a new shared package | Reusable | No second consumer yet |
| **Execute the run in the request that claims it (SSE open)** | No worker or queue; Cloud Run keeps CPU while a response streams | A client that disconnects leaves the lease to expire, then the next stream resumes |
| Background worker | Survives disconnects | Needs a queue and CPU outside a request |
| **Baseline emits quotes; the API runs one G6 for both modes** | One gate, one rule | Changes the baseline prompt and schema |
| Baseline without quotes | No baseline change | G6 would be weaker for baseline |

## Decision

1. **Layout.** Postgres, screener and agent-client adapters are in `apps/api/src/api/adapters`. `PgStore` implements all repositories and the audit log; `EvidenceRepository` is a second class, `PgEvidence`, because its `record` collides with `AuditLog.record`.
2. **Gate order.** G1 is a FastAPI dependency (so it precedes parameter validation). Message bodies are parsed by hand after G2 and the G3 kill switch, so 401, 404 and 429 precede 422. Errors are `{"detail": {"code": ...}}` and never echo input.
3. **Local identity.** `X-Local-User-Sub` (and optional `X-Local-User-Email`), honoured only when `API_LOCAL_IDENTITY=1`; settings refuse to load with it on Cloud Run (`K_SERVICE`). The user is the sub. Phase 6 replaces this with IAP JWT verification.
4. **Execution.** The `GET /events` request claims the run under a lease and executes it while the stream is open, with a 120-second deadline (two review rounds take about a minute; the lease is 150 seconds and must outlast it). Retrieved ids are stored before the next event is read; usage is added and checked against the ceilings; each event renews the lease. A request that cannot claim streams stored events, and waits for a live lease holder, claiming the run itself if that lease expires. Stored events carry stage and tool only; the final event is built from the run's result.
5. **Agent service.** `POST /runs` accepts optional `mode`, `context` and `limits`. The API's limits can only lower the runtime's turns and budget. History is quoted as data in the prompt. Baseline mode runs in the agent service and returns the same events as the agentic mode.
6. **Baseline quotes.** `BaselineDraft.citations` is a list of passage id plus exact quote, so the API's G6 checks baseline drafts like agentic ones.
7. **Screening.** `LocalStubScreener` flags and fails on marker text only. It is a test double until Model Armor (Phase 6); it never turns an error into a pass.
8. **Windows.** psycopg's async mode needs the selector event loop; `main()` and the tests set it.

## Consequences

### Positive

- Every gate is exercised against a real Postgres, with the real HTTP client talking to a fake agent: no paid calls.
- One G6 for both modes.

### Negative

- The baseline prompt and schema changed, so [baseline-v1](../results/baseline-v1.md) was produced with the old prompt and has not been re-run.
- Progress `latency_ms` is 0: the agent service does not report tool latency.
- The agent's history context is a prompt prefix, not a structured parameter of the SDK.

### Risks

- **A disconnecting client wastes a run until the lease expires.** The next stream resumes it, within the attempt limit.
- **The stub screener is not a content filter.** Nothing here claims G5 or G7 detect anything real until Phase 6.
- **Timeouts and ceilings are measured from what the runtime reports** (threat model).

## Evidence (fill in later)

`apps/api/tests`: each gate's error code, idempotency (including 20 concurrent posts and a 409), replay, resume with `Last-Event-ID`, simultaneous streams executing once, lease expiry and loss. A live run of outcome-01 is in the Step 5.4 report. No quality claim is made.

## Revisit when

- IAP and Model Armor are wired (Phase 6).
- Disconnected clients waste noticeable spend, which would favour a background worker.
