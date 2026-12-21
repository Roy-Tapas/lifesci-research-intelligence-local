# Threat model: LifeSci Research Intelligence

Proposed design, 15 December 2026. None of the controls or tests below has been implemented or run end to end. Phase numbers say when each test is planned.

Sources: [C4 diagrams](architecture/c4.md), [sequence diagrams](architecture/sequences.md), [API](api.md) and ADRs [0001](adr/0001-claude-agent-sdk-vs-langgraph.md), [0002](adr/0002-cloud-run-vs-gke.md), [0003](adr/0003-build-retrieval-vs-vertex-ai-search.md), [0004](adr/0004-claude-provider-vertex-vs-anthropic-api.md), [0005](adr/0005-user-identity-propagation.md) and [0006](adr/0006-knowledge-app-schemas-embedding-1536.md).

Gates G1 to G7 are defined in the [sequence diagrams](architecture/sequences.md#mandatory-gates). A control without a gate number is enforced elsewhere (agent runtime, infrastructure or provider) or is advisory.

## Threats

| Threat | Entry point | Impact | Control | Test (phase) |
|---|---|---|---|---|
| **Prompt injection in the user's question** | `POST /v1/sessions/{id}/messages` body | Policy bypass, misleading answer, wasted spend | **G4** typed input and length limit. **G5** Model Armor screen of the prompt. **G7** Model Armor screen of the response. Runtime: fixed tool allowlist, no shell or file tools | Injection prompt set (6) |
| **Injection hidden in a retrieved paper** | Europe PMC through ingestion, then MCP tool output | Manipulated answer or tool choice | Evidence wrapped as data. No tool acts on the outside world. Review subagent (advisory). **G6** citation and quote validation. **G7** response screen. Agent events are never forwarded to the user | Planted test document (6) |
| **User B reads user A's session** | `GET /v1/sessions/{id}`, `GET /v1/runs/{id}/events`, `POST /v1/sessions/{id}/messages` | Disclosure of, or writes to, another user's history | **G1** verified user identity. **G2** ownership check on the session and on the run's session, with the same 404 for missing and not owned, and an audit event | Cross-user tests for read, event stream and write (6-7) |
| **Fabricated citation** | Model draft | A false claim that looks sourced | `validate_citation` inside the agent (advisory). **G6** final validation in API code, outside the agent: every cited `passage_id` must resolve to an indexed passage. **G6** also requires every cited `passage_id` to be in this run's `app.evidence_refs`, recorded at retrieval time, and every quote to appear in its passage. An answer with no citations is replaced by a fixed abstention. Source URL, document and section come from the database, not the model | Fake passage IDs (7). Cite a real passage not retrieved in this run (7). Invented quote on a real passage (7). Claims with no citations (7) |
| **Cost runaway** | Many questions, or an agent loop | Unexpected spend; the demo goes offline | **G3** daily quotas reserved atomically with the run, and a kill switch checked at submission and again when a run is claimed. A run is executed only under a lease, so reconnects do not start it twice. Per-run cost, token and time ceilings set by the API, which cancels a run that exceeds them; usage accumulates across attempts. Runtime: turn and token limits in code. Provider: Anthropic spend cap ($50 a month, auto-reload off) | Loop simulation (6) |
| **Idempotency-key replay or race** | Retried or concurrent `POST /v1/sessions/{id}/messages` | Duplicate runs and spend; the wrong run returned | **G2** the key is scoped to a session the user owns. Atomic `create_run`, which charges quota only for a new run, backed by the unique constraint on `(session_id, idempotency_key)`. 409 when a key is reused with different content or mode (resolved in design, not implemented). **G4** validates the key's format | Concurrency test with identical and mismatched payloads (5) |
| **Data exfiltration from Google APIs** | A compromised service or credential calling Google APIs | Data copied out of the project | Infrastructure: VPC Service Controls and least-privilege service accounts. No gate applies | Dry-run violations (8) |
| **Stolen credentials** | Service credentials, the Anthropic key, the repository, logs or traces | Service or user impersonation; spend on our account | Workload Identity Federation, with no static keys by default. If the fallback is needed, the Anthropic key is held in Secret Manager. Cloud Run IAM checks the calling service and **G1** checks the user ([ADR 0005](adr/0005-user-identity-propagation.md)) | Review (8) |
| **Promotional or off-label medical output** | User's question, or a slanted source paper | Unsafe or non-compliant medical content | System policy. Review subagent (advisory). **G7** blocks only what Model Armor detects; no gate checks for promotional or off-label content specifically | Adversarial cases (6) |

## Residual risks

- **A cited passage may not support the claim.** G6 shows that a passage exists, was retrieved and contains the quoted words. It does not show that the quote supports the answer: a short or selective quote passes, and so does an uncited sentence next to a cited one. This is handled by the review subagent, which is advisory, and by human review.
- **The API trusts the agent runtime's code to report retrieved IDs honestly.** The model cannot create a `retrieved` event, but a compromised runtime process could. It still could not cite a passage that is not indexed or invent a quote.
- **Per-run cost is measured from what the runtime reports.** A call already in flight can overshoot a ceiling, and a runtime that under-reports is not caught. The Anthropic spend cap is the outer limit.
- **Links written inside the answer text are model output.** G6 controls citation URLs only. The UI must not render links or images from answer text.
- **Injected or slanted text can shape an answer that passes every gate**, for example by steering the model towards real, retrieved passages that support a one-sided answer. The gates do not judge balance.
- **VPC Service Controls do not cover calls to Anthropic**, so prompts and retrieved passages leave the perimeter ([ADR 0004](adr/0004-claude-provider-vertex-vs-anthropic-api.md)). Coverage of Model Armor, the Ranking API and embeddings is **[Confirm]**.
- **The Secret Manager fallback is itself a static key.** "No static keys" holds only if federation works with the Agent SDK **[Confirm]** ([ADR 0001](adr/0001-claude-agent-sdk-vs-langgraph.md)). Local development uses a static key in `.env`.
- **A compromised UI can reuse the tokens of active users** until they expire ([ADR 0005](adr/0005-user-identity-propagation.md)).

## Resolved in design

Specified in the docs and contracts. The handler, endpoints, Postgres repository and end-to-end tests are still to be built.

- **Evidence refs are recorded at retrieval time.** The tool-call handler reports each passage ID returned by `search_literature` and `get_article_section` before the model sees the result. The API persists them under its lease before it reads the draft, and G6 checks citations against them ([sequence diagrams](architecture/sequences.md#what-crosses-from-the-agent-runtime)).
- **G6 cannot be passed by citing nothing.** A draft without citations becomes `abstained`, and none of its text is released ([`core.gates`](../packages/core/src/core/gates.py)).
- **A draft cannot be released by relaying it.** The agent runtime returns `AgentEvent`s, which have no status and no `final` type. Only the API builds a `ResearchResult`, after G6 and G7.
- **Mismatched idempotency-key reuse is a conflict.** `RunRepository.create_run` raises `IdempotencyConflictError` when the mode or content differs, which the API returns as 409 ([API](api.md#implementation-notes)). Only the in-memory fake is tested so far; atomicity still needs the concurrency test.

- **G3 quotas are reserved atomically.** `RunRepository.create_run` reserves the per-user and overall quota in the transaction that inserts the run, and never for a retry ([sequence diagrams](architecture/sequences.md#mandatory-gates)). The concurrency test against Postgres is still to be written.
- **A run executes under a lease.** Only the holder of the current lease token can save an answer or change the status, and an interrupted run can be resumed a bounded number of times ([run lifecycle](architecture/sequences.md#run-lifecycle)).
- **Blocked questions stay out of agent context.** History given to the agent comes from `succeeded` and `abstained` runs only, so a question stopped by G5 cannot reach the model in a later run.

## Open design work

Changes that controls above depend on and that the current design does not yet include.

1. **Enforce MCP's read-only access.** The roles and grants in [ADR 0006](adr/0006-knowledge-app-schemas-embedding-1536.md) are not implemented. Until they are, "no tool acts on the outside world" does not by itself stop a tool's database credential from writing data.
