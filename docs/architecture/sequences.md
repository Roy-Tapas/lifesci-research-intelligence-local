# Sequence diagrams: LifeSci Research Intelligence

Proposed design, 14 December 2026. Nothing has been built or measured.

See the [C4 diagrams](c4.md), [ADR 0001](../adr/0001-claude-agent-sdk-vs-langgraph.md), [ADR 0004](../adr/0004-claude-provider-vertex-vs-anthropic-api.md) and [ADR 0005](../adr/0005-user-identity-propagation.md).

## Mandatory gates

Each gate runs in API code. In the diagrams it is a shaded, numbered box on the API, and `break` shows what happens when it fails.

| Gate | Check |
|---|---|
| G1 | Verify the IAP JWT |
| G2 | Session and run ownership |
| G3 | Kill switch, before the body is parsed and again when a run is claimed. Daily quotas (10 questions per user, 100 overall), reserved in the transaction that creates a new run |
| G4 | Input validation (up to 2,000 characters, typed contract) |
| G5 | Model Armor screen of the question |
| G6 | At least one citation. Every cited ID is an indexed passage and is in this run's `app.evidence_refs` (retrieved in this run). Every quote appears in its passage |
| G7 | Model Armor screen of the response: answer, limitations and quotes together |

Limits and status codes are proposed values. A gate that cannot run is never skipped.

### Outcomes

This is the one definition of what each outcome looks like. Other documents link here.

| Where | What happened | HTTP | Run status | Final event | User sees |
|---|---|---|---|---|---|
| G1 | Missing or invalid JWT | 401 | No run | None | Nothing. Audit event recorded |
| G2 | Session or run missing, or owned by someone else | 404 | No run, or unchanged | None | Nothing. Audit event recorded |
| G3 | Kill switch on | 429 | No run, or unchanged if it was waiting to be claimed | None | Try again later |
| G3 | Daily limit reached, new question | 429 | No run | None | Limit reached |
| G4 | Invalid request | 422 | No run | None | Validation error |
| Submission | Idempotency key reused with a different mode or content | 409 | Unchanged | None | Conflict |
| G5 | Question flagged | 202 | `blocked` | `blocked` | No answer |
| G5 | Screen unavailable | 503 | `queued`, unscreened | None | Try again |
| G6 | Draft has no citations | 200 stream | `abstained` | `abstained` | Fixed "insufficient evidence" message |
| G6 | Unknown or unretrieved passage, or a quote not in its passage | 200 stream | `blocked` | `blocked` | No answer |
| G7 | Response flagged | 200 stream | `blocked` | `blocked` | No answer |
| G7 | Screen unavailable | 200 stream | `failed` | `failed` | No answer |
| Run | Error, timeout or a per-run ceiling exceeded | 200 stream | `failed` | `failed` | No answer |
| Run | Lease expired and no attempts remain | 200 stream | `failed` | `failed` | No answer |
| Run | All gates passed | 200 stream | `succeeded` | `succeeded` | Answer, citations, limitations |

"Final event" is a `RunEvent` with `type: final` whose `result` has that status. Every run that finishes sends one, including a failed run. An event with `type: error` means that this stream ended without an outcome, for example because its worker lost the lease; it does not change the run's status, and the client can reconnect. A `blocked` or `failed` run is not retried automatically.

### What crosses from the agent runtime

The API calls the agent runtime and reads a one-way stream of internal events: stage, tool, retrieved, usage and finally one draft ([`AgentEvent`](../../packages/core/src/core/contracts.py)). These events are untrusted and are never forwarded to the user. The API builds every user-facing event itself: progress events from enum values only, and the final event only after G6 and G7.

G6 depends on `app.evidence_refs` being written at retrieval time. The tool-call handler, which is trusted code in the agent runtime, reads the `passage_id`s from each `search_literature` and `get_article_section` result and emits them as a `retrieved` event before it passes the result to the model. The IDs are never taken from model output. The API persists each `retrieved` event, under the run it called and the lease it holds, before it reads the next event, so all IDs are stored before it sees the draft. If a write fails, the API cancels the run. No acknowledgement is sent back, and the agent runtime has no database access and no route into the API.

### Per-run ceilings

The API sends each run its limits: cost, tokens, turns and a timeout. The runtime enforces turns and tokens in code and emits a `usage` event after each model call and each paid tool call, including the embedding and reranking cost that `search_literature` reports. The API adds usage to the run under its lease, so the total covers every attempt, and cancels the run when a ceiling or the timeout is exceeded. A call already in flight can overshoot, and usage is reported by the runtime, so the Anthropic spend cap remains the outer limit.

Cloud Run IAM checks that the caller is the UI service account before a request reaches API code ([ADR 0005](../adr/0005-user-identity-propagation.md)). Tool allowlists, turn limits and deadlines also apply inside the agent runtime, but they are not a substitute for any gate above.

## 1. Baseline RAG

The agent runtime makes one direct Claude API call, without the Agent SDK harness.

```mermaid
sequenceDiagram
    participant UI as Gradio UI
    box rgb(225,235,250) FastAPI API
        participant API
    end
    participant Armor as Model Armor
    participant DB as Cloud SQL
    participant RT as Agent runtime
    participant MCP as MCP retrieval
    participant AP as Agent Platform
    participant Claude as Claude (Anthropic API)

    UI->>API: POST /v1/sessions/{id}/messages (IAP JWT, idempotency key)
    Note over UI,API: Cloud Run IAM has already checked the UI service account

    rect rgb(255,236,179)
        Note over API: GATE G1: verify IAP JWT
        break missing or invalid
            API-->>UI: 401
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G2: session ownership
        API->>DB: Look up session owner
        break not the owner
            API-->>UI: 404
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G3, first part: kill switch, before the body is parsed
        break switched off
            API-->>UI: 429
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G4: validate input
        break invalid
            API-->>UI: 422
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G3, second part: daily quotas
        API->>DB: One transaction: reserve quota, insert run and user message
        Note over API,DB: A retry with the same key returns the existing run and reserves nothing
        break limit reached
            API-->>UI: 429, nothing stored
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G5: screen prompt, unless this run already has a verdict
        API->>Armor: Screen question
        Armor-->>API: Verdict
        API->>DB: Record verdict (pass: claimable, flagged: run blocked)
        break flagged
            API-->>UI: 202 run_id, status blocked
        end
        break unavailable
            API-->>UI: 503, run stays unscreened and cannot start
        end
    end

    API-->>UI: 202 run_id
    UI->>API: GET /v1/runs/{id}/events (SSE)
    Note over API: G1 and G2 apply again to this request

    API->>DB: Claim run (kill switch checked again)
    DB-->>API: Question and lease token
    Note over API,DB: Without a claim, this connection starts nothing
    API->>DB: Load agent context (succeeded and abstained runs only)
    API->>RT: Run baseline RAG (question, context, run_id, limits)
    RT->>MCP: search_literature(query, filters, top_k)
    MCP->>AP: Embed query
    AP-->>MCP: Query vector
    par Dense search
        MCP->>DB: pgvector search
    and Lexical search
        MCP->>DB: BM25 search with drug synonyms
    end
    DB-->>MCP: Candidates
    Note over MCP: Reciprocal rank fusion
    MCP->>AP: Rerank candidates
    AP-->>MCP: Ranked order
    MCP-->>RT: Passages with passage IDs
    Note over RT: Tool-call handler (trusted code) reads the returned IDs
    RT-)API: retrieved event: passage IDs
    API->>DB: Insert into app.evidence_refs, if the lease is still held
    API-->>UI: Progress events (stage names only)

    RT->>Claude: One Messages API call (inference_geo us)
    Note over RT,Claude: Leaves VPC-SC. Passages are sent as data, not instructions
    Claude-->>RT: Draft answer, passage IDs with quotes, limitations
    RT-)API: draft event

    rect rgb(255,236,179)
        Note over API: GATE G6: validate citations
        API->>DB: Load the cited passages that are indexed and in this run's evidence_refs
        DB-->>API: Stored passages
        Note over API: Check each quote against its passage and build citations from the stored rows
        break an ID is missing or a quote is not in its passage
            API-->>UI: SSE final event: blocked, no answer
        end
        break the draft has no citations
            API-->>UI: SSE final event: abstained, fixed message, no model text
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G7: screen response
        API->>Armor: Screen answer, limitations and quotes
        Armor-->>API: Verdict
        break flagged
            API-->>UI: SSE final event: blocked, no answer
        end
        break unavailable
            API-->>UI: SSE final event: failed, no answer
        end
    end

    API->>DB: One transaction, if the lease is still held: run status and assistant message with its validated result
    API-->>UI: SSE final event: validated answer
```

If the retrieved passages do not support an answer, the draft has no citations and G6 makes the run `abstained`. The user sees a fixed message written by the application, so there is no model text for G7 to screen. The same happens to a draft that makes claims but cites nothing.

## 2. Agentic run

The supervisor and subagents run in the agent runtime with the Claude Agent SDK. Claude calls are grouped to keep the diagram readable; each subagent makes its own, through the Anthropic API.

```mermaid
sequenceDiagram
    participant UI as Gradio UI
    box rgb(225,235,250) FastAPI API
        participant API
    end
    participant Armor as Model Armor
    participant DB as Cloud SQL
    box rgb(235,235,235) Agent runtime, concurrency 1
        participant Sup as Supervisor
        participant Res as Research subagent
        participant Rev as Review subagent
        participant H as Tool-call handler
    end
    participant MCP as MCP retrieval
    participant Claude as Claude (Anthropic API)

    UI->>API: POST /v1/sessions/{id}/messages (IAP JWT, idempotency key)
    Note over UI,API: Cloud Run IAM has already checked the UI service account

    rect rgb(255,236,179)
        Note over API: GATES G1 to G5, in the same order as diagram 1
        API->>DB: One transaction: reserve quota, insert run and user message
        API->>Armor: Screen question
        Armor-->>API: Verdict
        API->>DB: Record verdict
        break any gate fails
            API-->>UI: Rejected, as in diagram 1
        end
    end

    API-->>UI: 202 run_id
    UI->>API: GET /v1/runs/{id}/events (SSE)
    Note over API: G1 and G2 apply again to this request

    API->>DB: Claim run (kill switch checked again)
    DB-->>API: Question and lease token
    API->>DB: Load agent context (succeeded and abstained runs only)
    API->>Sup: Run request with question, context, run_id, limits
    Sup->>Claude: Plan the research
    Claude-->>Sup: Plan

    Sup->>Res: Delegate research
    loop Until enough evidence or turn limit
        Res->>Claude: Choose next step
        Claude-->>Res: Tool request
        Res->>H: search_literature
        H->>MCP: search_literature
        MCP->>DB: Hybrid search
        DB-->>MCP: Passages
        MCP-->>H: Ranked passages with IDs
        H-)API: retrieved event: passage IDs
        API->>DB: Insert into app.evidence_refs, if the lease is still held
        H-->>Res: Ranked passages with IDs
        Res->>H: get_article_section
        H->>MCP: get_article_section
        MCP->>DB: Read section
        DB-->>MCP: Section passages
        MCP-->>H: Bounded passages with IDs
        H-)API: retrieved event: passage IDs
        API->>DB: Insert into app.evidence_refs, if the lease is still held
        H-->>Res: Bounded passages with IDs
    end
    Res-->>Sup: Findings with passage IDs
    Sup-)API: stage and tool events
    API-->>UI: SSE progress events, built by the API from enum values

    Sup->>Rev: Delegate claim review
    Rev->>MCP: validate_citation(passage ID)
    MCP->>DB: Check existence and provenance
    DB-->>MCP: Result
    MCP-->>Rev: Exists or not
    Rev->>Claude: Check claims against passages
    Claude-->>Rev: Claim assessment
    Rev-->>Sup: Supported and unsupported claims
    Note over Rev: Advisory only, G6 decides what is released

    Sup->>Claude: Draft from reviewed findings
    Claude-->>Sup: Draft answer, passage IDs with quotes, limitations
    Sup-)API: draft event

    rect rgb(255,236,179)
        Note over API: GATE G6: validate citations
        API->>DB: Load the cited passages that are indexed and in this run's evidence_refs
        DB-->>API: Stored passages
        Note over API: Check each quote against its passage and build citations from the stored rows
        break an ID is missing or a quote is not in its passage
            API-->>UI: SSE final event: blocked, no answer
        end
        break the draft has no citations
            API-->>UI: SSE final event: abstained, fixed message, no model text
        end
    end
    rect rgb(255,236,179)
        Note over API: GATE G7: screen response
        API->>Armor: Screen answer, limitations and quotes
        Armor-->>API: Verdict
        break flagged
            API-->>UI: SSE final event: blocked, no answer
        end
        break unavailable
            API-->>UI: SSE final event: failed, no answer
        end
    end

    API->>DB: One transaction, if the lease is still held: run status and assistant message with its validated result
    API-->>UI: SSE final event: validated answer
```

## Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: create run with its question
    queued --> blocked: G5 flags the question
    queued --> running: claim, after G5 passes
    running --> running: claim again, lease expired and attempts remain
    running --> failed: lease expired, no attempts remain
    running --> succeeded: answer released
    running --> abstained: insufficient evidence
    running --> blocked: G6 or G7 fails
    running --> failed: error
    succeeded --> [*]
    abstained --> [*]
    blocked --> [*]
    failed --> [*]
```

- Only the holder of the run's lease executes it. The API renews the lease while the run is in progress.
- A second connection to the event stream (a reconnect or another tab) does not start the run again. It receives the run's stored events and outcome.
- A run whose lease has expired is interrupted. A retry with the same idempotency key returns the same run, and the next event stream claims it again. The new attempt starts from the beginning, with the earlier attempt's evidence refs deleted.
- A worker that has lost its lease cannot save an answer or change the status.
- The four terminal statuses never change.

## Notes

- G6 shows that each cited passage exists, was retrieved in this run and contains the quoted words. It does not show that the passage supports the claim; the review subagent and the groundedness evaluation address that.
- Screening of retrieved passages is not drawn. Passages are treated as untrusted data.
- Retries with the same idempotency key, mode and content must not create a second message or run. Reusing the key with a different mode or content returns 409.
- Failed and withheld runs are recorded with their status and cost.
- A G5 failure records a run with status `blocked`, without any agent or model call, so the 202 response can carry a `run_id` (see [api.md](../api.md)).
- Which request the run executes in is **[Confirm]**. The diagrams run it while the event stream is open, because Cloud Run may limit CPU after a response has been returned.
