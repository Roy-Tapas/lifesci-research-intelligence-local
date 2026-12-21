# 0008: Ports and adapters, with `core` free of infrastructure

## Status

Accepted

## Date

2026-12-15

## Context

Mandatory controls must live in application code, outside the agent's discretion, and every function needs a unit test (project rules). The system also depends on several things that are slow, paid or likely to change: Cloud SQL, Model Armor, Agent Platform, the Anthropic API and the Claude Agent SDK.

[ADR 0001](0001-claude-agent-sdk-vs-langgraph.md) puts the agent runtime behind a port and [ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md) does the same for retrieval. Neither records the general rule: what goes behind a port, where implementations live and what `core` may depend on. Without it, gate logic is likely to end up in FastAPI route handlers next to SQL.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Call SDKs and the database directly from handlers** | Least code at the start | Gates cannot be unit tested without infrastructure; replacing a dependency touches control logic |
| **Ports and adapters, with Protocols in `core`** | Gates are testable with in-memory fakes; runtimes and providers can be swapped; dependency direction is checkable | More files and some mapping code; risk of adding interfaces nobody needs |
| **Full layered or clean architecture** (use-case classes, DI container, separate domain model) | Strong separation in a large team or codebase | Far more structure than a small project with one developer needs |

## Decision

Use ports and adapters, kept small.

1. **`packages/core` holds the contracts, the port Protocols, the errors that cross them and gate decision logic that needs no I/O** (for example G6 in `core.gates`). It may import the standard-library modules it needs for typing and data, Pydantic and itself. It imports no web framework, database driver, cloud SDK, model SDK or MCP library.
2. **Dependencies point inwards.** Services and apps import `core`; `core` imports none of them.
3. **Adapters live with the code that owns the dependency**, not in `core`: Postgres repositories for `app` and the Model Armor client in `apps/api`, retrieval against `knowledge` and Agent Platform in `packages/retrieval`, the Agent SDK integration in `services/agent`. Concrete adapters are chosen where each service starts up.
4. **Gates depend only on ports and contracts.** Gate logic does not import an adapter, and route handlers do not contain SQL or SDK calls.
5. **Ports are `typing.Protocol`s.** Adapters do not inherit from them. Each port has an in-memory fake that mypy checks against it.
6. **A port's docstring is part of the contract** where the type cannot express it: atomicity, idempotency and whether the caller must check ownership first. An adapter needs tests for those properties against the real dependency; passing with the fake is not evidence.

### What does not get a port

- Pydantic models, pure functions and validation logic.
- FastAPI routing and the Gradio UI. They are entry points and call inwards.
- Configuration, logging and tracing setup.
- Ingestion's internal stages (parsing, chunking). Ingestion can use its libraries directly.

A new port needs a gate or other application logic that has to be tested without the dependency, or a second implementation that is actually planned.

## Consequences

### Positive

- G1 to G7 can be unit tested without a database or network.
- The LangGraph comparison and a managed retrieval service remain adapter-sized changes.
- The dependency rule is enforced by a test, [`test_architecture.py`](../../packages/core/tests/test_architecture.py).

### Negative

- Each new port means a Protocol, a fake and an adapter to keep in step.
- Some mapping between database rows and contracts is written by hand.

### Risks

- **Fakes drift from adapters.** A fake can pass while the real adapter is not atomic. Mitigation: integration tests for the properties named in point 6, added with each adapter.
- **The rule erodes.** Mitigation: the architecture test allowlists what `core` may import. Extending the list is a visible change for review. It does not check points 3 and 4, which stay a review responsibility until those packages have code.

## Evidence (fill in later)

- Gate unit tests run without Postgres, network access or credentials.
- Integration tests for atomic `RunRepository` operations against PostgreSQL 17.
- The LangGraph adapter added without changes to gate logic.

## Revisit when

- A port has one trivial implementation and no test that needs it.
- Two services need the same adapter, which may justify a shared package.
- `core` needs a dependency outside the allowlist.
