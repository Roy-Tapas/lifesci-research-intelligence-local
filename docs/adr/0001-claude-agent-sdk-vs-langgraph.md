# 0001: Claude Agent SDK as the primary agent runtime, LangGraph later

## Status

Accepted

## Date

2026-12-14

## Context

The assistant answers research questions from a licensed public corpus with passage-level citations. After a baseline RAG flow, it needs a supervisor with research and review subagents, tool allowlists, validation hooks, bounded turns and saved session history (design blueprint (private), sections 3, 8 and 9; [product brief](../product-brief.md)).

The project also aims to show the AI engineering lifecycle with Claude's native harness, then compare it with explicit graph orchestration. Claude is called through the Anthropic API ([ADR 0004](0004-claude-provider-vertex-vs-anthropic-api.md)).

Mandatory controls (authentication, Model Armor, citation validation, quotas) must live in application code whichever runtime is chosen, so no runtime is chosen for providing them.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Claude Agent SDK** | Subagents, hooks, permissions, MCP, Skills and context compaction built in | Claude-specific; one CLI subprocess per session with state on local disk |
| **LangGraph** | Explicit graph routing, interrupts and durable checkpoints; portable across models | More state design and code to own; subagents and tool gating are ours to build |
| **Own loop on the Messages API** | Smallest surface; full control; easy to test | We would build delegation, compaction and session handling ourselves |
| **Google ADK** | GCP-native, with a managed agent runtime | Does not serve the goal of showing the Claude harness |

## Decision

1. Build a **baseline RAG flow directly on the Claude API** first, with no agent harness. It gives a reference for quality, latency and cost.
2. Use the **Claude Agent SDK** as the primary harness for agentic runs.
3. Put it behind an `AgentOrchestrator.run` port, alongside `KnowledgeRetriever.search` and `SessionRepository.load/save`.
4. Add a **LangGraph** adapter later, after the first release is stable, and compare it using the same model, corpus, retrieval, test cases and, where feasible, prompts. Model and framework are never changed at the same time.

The main reason is that subagents, hooks and MCP come ready-made, which puts project effort into retrieval, controls and evaluation.

## Consequences

### Positive

- Less orchestration code to write for the first release.
- The knowledge tools are exposed over MCP, so a later LangGraph adapter can reuse them.
- The API, policies, corpus and evaluation set stay the same across runtimes.
- The SDK can export OpenTelemetry metrics, logs and traces (traces are flagged as beta) ([hosting guide](https://code.claude.com/docs/en/agent-sdk/hosting), checked 2026-12-14).

### Negative

- Each running session is a subprocess. The hosting guide suggests 1 GiB of RAM and 1 CPU per agent as a starting point. This shapes [ADR 0002](0002-cloud-run-vs-gke.md).
- Transcripts are written to local disk, which is lost when an instance is replaced. A `SessionStore` adapter can mirror them to durable storage.
- Built-in shell, file and unrestricted network tools must be disabled explicitly.
- The SDK reads settings and memory files from disk by default. Both must be turned off so that one user's context cannot reach another.
- The later comparison means building a second adapter with its own streaming, session and tool handling.

### Risks

- **Session mirroring is best-effort.** A failed write is dropped and reported as `mirror_error`. Mitigation: application tables in Postgres remain the record of conversation history, and history can be rebuilt from a summary plus recent turns.
- **Federated credentials.** Whether the SDK's subprocess works with workload identity federation on Cloud Run is **[Confirm]**. Fallback: an API key from Secret Manager.
- **Trace coverage.** Which events the SDK exposes is **[Confirm]**. Mitigation: instrument tool calls and policy gates in our own code.
- **SDK change.** Mitigation: pin the version and run the evaluation set before upgrading.
- **Cost of subagents.** Mitigation: turn and token limits, and the targets of under $0.50 on average and $1.00 at most per agentic run (targets, not measured).

## Evidence (fill in later)

- Baseline RAG against agentic RAG: Recall@10, groundedness, p95 latency, cost per answer.
- Session resume after a Cloud Run instance is replaced.
- Adversarial tests showing no unauthorised tool use.
- Peak memory per session.
- Claude Agent SDK against LangGraph: quality, latency, cost, recovery, controllability, maintenance effort.

## Revisit when

- The LangGraph comparison shows a clear advantage on the measures above.
- The product needs durable human-approval interrupts or fixed, auditable workflow steps.
- A second model provider becomes a requirement.
- Agentic runs cannot meet the latency or cost targets.
- The SDK cannot authenticate or resume sessions reliably on Cloud Run.
