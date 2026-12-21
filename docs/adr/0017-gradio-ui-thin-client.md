# 0017: Gradio UI as a thin client of the API

## Status

Accepted

## Date

2026-12-20

## Context

Step 5.5 adds the user interface. The project rule is Gradio UI -> FastAPI API -> agent runtime -> MCP tools -> Postgres, and the UI never calls the database or the model. Mandatory controls live in the API ([ADR 0016](0016-api-gates-execution-and-adapters.md)). Identity in Phase 5 is the local test identity of [ADR 0005](0005-user-identity-propagation.md). Installed Gradio is 6.34.0: `gr.Chatbot` has no `type` argument and takes a list of `{"role", "content"}` dicts.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Thin client over HTTP (httpx), contracts from `core`** | Boundary is enforced by what the app can import; same models as the API | UI depends on the `core` package |
| **UI calls the agent or database directly** | Fewer hops | Skips gates G1 to G7; breaks the architecture |
| **Mirror the contracts in the UI** | No shared dependency | Contracts can drift |

## Decision

`apps/ui` imports only `core.contracts` and talks to the API with httpx. It creates a session on a browser session's first question, sends a new idempotency key (UUID hex) with every question, and sends `X-Local-User-Sub` from `UI_LOCAL_USER` (default `local-dev`) with `X-Local-User-Email`. The API must run with `API_LOCAL_IDENTITY=1`. Progress comes from the SSE stream; the answer and citations come only from the `final` event. The question box is limited to 2,000 characters, matching `MessageRequest`. Error codes map to fixed messages (quota 429, kill switch 429, screening 503, and so on). The answer is shown through Gradio's Markdown with `sanitize_html` left on, and is treated as data.

## Consequences

### Positive

- Every control still runs in the API; the UI cannot bypass one.
- Each outcome in the [outcomes table](../architecture/sequences.md#outcomes) has a defined message.

### Negative

- A retry after a lost connection is a new question with a new key, so it is charged against the quota. The UI does not resume a stream.
- The local identity header is sent by the UI itself, so it proves nothing. Phase 6 forwards the IAP JWT and a service ID token instead.

### Risks

- The local identity header on a reachable API lets anyone pick a user. Mitigation: the API refuses it on Cloud Run, and both services bind to 127.0.0.1.
- Gradio's Markdown rendering of model text. Mitigation: HTML sanitising stays on.

## Evidence (fill in later)

- Unit tests with a mocked API cover SSE parsing, each final status and each error code.
- A manual run in a browser against the live stack.

## Revisit when

- IAP is added (Phase 6), or the UI is replaced by another client.
- Gradio changes the Chatbot message format.
