# 0007: Expose retrieval through a remote MCP server, not direct tool calls

## Status

Accepted

## Date

2026-12-15

## Context

Both the baseline RAG flow and the agentic flow need to search the corpus and read passages. [ADR 0001](0001-claude-agent-sdk-vs-langgraph.md) and [ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md) assume the retrieval tools are exposed over MCP, but neither compares MCP with calling retrieval code directly.

The choice matters for four reasons:

- Tool arguments are chosen by the model and tool results contain untrusted text, so the code that serves them should hold as little access as possible.
- [ADR 0006](0006-knowledge-app-schemas-embedding-1536.md) gives retrieval read-only access to the `knowledge` schema and no access to `app`, while the agent runtime has no database access at all ([C4](../architecture/c4.md)).
- Gate G6 depends on trusted code seeing every passage ID that a tool returns, before G6 runs ([sequence diagrams](../architecture/sequences.md#mandatory-gates)).
- A LangGraph adapter is planned, and it should be compared on the same tools.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Remote MCP server, as its own Cloud Run service** | Separate service account and database role; the agent runtime holds no database credential; the same tools serve any runtime; tools can be tested without an agent | A network hop and a possible second cold start on every run; another service to deploy, authenticate and monitor |
| **In-process tools in the agent runtime** (Agent SDK custom tools) | No extra service or hop; simple to intercept | The runtime that hosts the model loop would need a database credential and Agent Platform access; tools are tied to one SDK |
| **Direct calls to `KnowledgeRetriever`, no tool protocol** | Least code for baseline RAG; typed end to end | The agentic flow still needs a tool layer, so there would be two paths; same credential problem as in-process tools |

## Decision

Serve the retrieval tools from a **remote MCP server over Streamable HTTP**, deployed as its own internal Cloud Run service. The main reason is the privilege boundary: database and Agent Platform access stay out of the process that runs the model loop.

1. **One path for both modes.** Baseline RAG calls `search_literature` on the same server as the agentic flow. It calls the tool from code, without giving the model a choice of tools. Baseline and agentic results are therefore compared on identical retrieval.
2. **The MCP server is a thin layer.** It validates input and output against [`core.tools`](../../packages/core/src/core/tools.py) and delegates search to a `KnowledgeRetriever` implementation ([ADR 0008](0008-ports-and-adapters.md)). It holds no gate logic.
3. **Only the agent runtime may call it.** Cloud Run IAM grants invoke rights to the agent runtime's service account alone, as in [ADR 0005](0005-user-identity-propagation.md). No user token is forwarded to it.
4. **The evidence handler sits on the client side, in the agent runtime.** Every tool call, in both modes, goes through one trusted handler that calls the MCP server, reads the returned `passage_id`s and emits them to the API as a `retrieved` event, before the result is given to the model. The event travels on the one-way stream that the API is already reading, and the API persists it before it reads the draft; no acknowledgement is needed. The Agent SDK must not be connected to the MCP server in any way that bypasses this handler.
5. **MCP is not the path for gates.** The API checks citations (G6) against the database through its own adapter. `validate_citation` is an advisory tool for the agent and never decides what is released.

## Consequences

### Positive

- "The model loop has no database access" remains true.
- MCP's database permissions can be tested as one rule.
- A LangGraph adapter can reuse the tools unchanged.

### Negative

- Each tool call adds a network round trip, and an idle MCP service adds a cold start on top of the agent runtime's.
- A tool change spans the contract, the server and its deployment.
- The agent runtime needs to obtain and refresh an ID token for the MCP service.

### Risks

- **Handler bypass.** If the SDK calls the server directly, passage IDs go unrecorded. G6 then fails closed, because the cited IDs are not in `app.evidence_refs`, but valid answers are blocked. Mitigation: register only handler-backed tools with the SDK, and test that every exposed tool passes through the handler.
- **SDK integration.** Whether the handler is best built as in-process SDK tools that proxy to the server or as SDK hooks around a remote server is **[Confirm]**. Either must satisfy point 4.
- **Latency.** The extra hop and cold start count against AC-04. Mitigation: measure them separately; fallback: minimum instances 1 for the MCP service, at extra cost.

## Evidence (fill in later)

- Calls from any service account other than the agent runtime's are refused.
- Every tool exposed to the model passes through the evidence handler.
- p95 overhead of the MCP hop, warm and cold.
- Baseline and agentic runs return the same passages for the same `search_literature` input.

## Revisit when

- The MCP hop or cold start is a material reason for missing AC-04.
- Retrieval needs per-user permissions, which would require a user identity at the MCP server.
- A tool needs to write data or act outside the system.
