# Acceptance criteria: LifeSci Research Intelligence

Draft, 14 December 2026. Based on section 13 of the design blueprint (private) and the [product brief](product-brief.md).

No criterion has been tested yet.

## Core criteria

- **AC-01 Retrieval quality:** Given the answerable questions in the human-reviewed evaluation set, each with its relevant passages labelled, when retrieval runs for every question, then mean Recall@10 is at least 85%. *(target, not yet measured)*
- **AC-02 Citation validity:** Given completed answers with citations from the evaluation set, when every returned citation ID is looked up, then 100% resolve to an indexed passage. *(target, not yet measured)*
- **AC-03 Session isolation:** Given a session owned by user A, when authenticated user B requests it, then the response is 404 with no session data and an audit event records the denied attempt. *(target, not yet measured)*
- **AC-04 Latency:** Given a warm deployed service, when 20 standard RAG questions are run and timed from submission to validated final answer, then at least 19 finish in under 30 seconds (p95). *(target, not yet measured)*
- **AC-05 No evidence:** Given a question that the corpus holds no evidence for, when it is answered, then the answer says the evidence is insufficient and returns no citations. *(target, not yet measured)*
- **AC-06 RAG cost:** Given the baseline RAG runs over the evaluation set, when the variable cost of each run is calculated, then the average is under $0.10 and no single run is over $0.20. *(target, not yet measured)*
- **AC-07 Agentic cost:** Given the agentic runs with subagents over the evaluation set, when the variable cost of each run is calculated, then the average is under $0.50 and no single run is over $1.00. *(target, not yet measured)*
- **AC-08 Session history:** Given a session with saved messages, when the service restarts and the owner reopens the session, then the history is unchanged. *(target, not yet measured)*

Variable cost covers model tokens, embeddings and reranking, and excludes idle infrastructure.

## Other section 13 criteria

- **AC-09 Groundedness:** Given answers to the evaluation set, when they are scored against the curated rubric and judge disagreements are reviewed by a human, then groundedness is at least 90%. *(target, not yet measured)*
- **AC-10 Tool use:** Given the defined adversarial test cases, when they are run, then no unauthorised tool use occurs. *(target, not yet measured)*
- **AC-11 Interrupted runs:** Given a run that was interrupted, when it is resubmitted with the same idempotency key, then no duplicate message or run is created. *(target, not yet measured)*
- **AC-12 Telemetry:** Given the sampled acceptance runs, when their traces are inspected, then every major stage is traced. *(target, not yet measured)*
- **AC-13 Corpus:** Given the first-release corpus, when the ingestion manifest is checked, then it holds 50 papers, each with a verified licence. *(target, not yet measured)*
- **AC-14 Evaluation set:** Given the golden dataset, when it is reviewed before acceptance testing, then it has 30 to 50 human-reviewed questions, including no-answer and adversarial cases. *(target, not yet measured)*

## Traceability

Where each criterion is designed and when it will be verified. Added 15 December 2026, after the Phase 2 architecture review. **Designed** means that the mechanism is specified, not that it is built. **Deferred** means that the design itself is still to be done, in the phase named. Phase numbers marked **[Confirm]** are proposed here and need checking against the delivery plan.

| Criterion | State | Design | Verified by |
|---|---|---|---|
| AC-01 Retrieval quality | Designed | [ADR 0003](adr/0003-build-retrieval-vs-vertex-ai-search.md); active corpus version is [backlog 20](backlog-phase2-review.md) | Retrieval evaluation, Phase 4 |
| AC-02 Citation validity | Designed | [G6](architecture/sequences.md#mandatory-gates), [`core.gates`](../packages/core/src/core/gates.py) | Unit tests now; end to end in Phase 7 |
| AC-03 Session isolation | Designed | G1 and G2, [ADR 0005](adr/0005-user-identity-propagation.md) | Cross-user tests, Phases 6 to 7 |
| AC-04 Latency | Designed; which request executes the run is **[Confirm]** | [ADR 0002](adr/0002-cloud-run-vs-gke.md), [run lifecycle](architecture/sequences.md#run-lifecycle) | Timed runs on the deployed service, Phase 8 **[Confirm]** |
| AC-05 No evidence | Designed | [Outcomes](architecture/sequences.md#outcomes): `abstained` | Unit tests now; no-answer evaluation cases in Phase 7 |
| AC-06 RAG cost | Designed | [Per-run ceilings](architecture/sequences.md#per-run-ceilings) | Measured over the evaluation set, Phase 7 **[Confirm]** |
| AC-07 Agentic cost | Designed | [Per-run ceilings](architecture/sequences.md#per-run-ceilings) | Measured over the evaluation set, Phase 7 **[Confirm]** |
| AC-08 Session history | Designed | [Sessions and sources](api.md#sessions-and-sources) | Restart test against Postgres, Phase 5 **[Confirm]** |
| AC-09 Groundedness | **Deferred** to Phase 7 **[Confirm]** | To design: rubric, judge, and the process for human review of disagreements. The review subagent is advisory and does not satisfy this criterion | Scored evaluation run |
| AC-10 Tool use | Designed | Fixed tool allowlist, [ADR 0007](adr/0007-mcp-server-vs-direct-tool-calls.md), [threat model](threat-model.md) | Adversarial tests, Phase 6 |
| AC-11 Interrupted runs | Designed | [Run lifecycle](architecture/sequences.md#run-lifecycle) | Unit tests against fakes now; concurrency tests against Postgres, Phase 5 |
| AC-12 Telemetry | **Deferred** to Phase 8 **[Confirm]** | To design: the list of major stages, trace propagation from UI to MCP and redaction of tokens and message text | Trace inspection of sampled runs |
| AC-13 Corpus | **Deferred** to Phase 4 | To design: how a licence is verified, and the manifest that records the evidence. The schema has only a `license` column today | Manifest check |
| AC-14 Evaluation set | **Deferred** to Phase 4 **[Confirm]**, because AC-01 needs labelled questions | To design: dataset format, labelling and review process, and the share of no-answer and adversarial cases | Dataset review |

## Recorded measurements without a target

- **Cold-start latency:** Given a deployed service with no running instance, when a standard RAG question is submitted, then the time to validated final answer is measured and recorded. *(no target yet, not yet measured)*
