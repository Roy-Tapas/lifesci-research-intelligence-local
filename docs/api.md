# API: LifeSci Research Intelligence

Design of 15 December 2026. Implemented in `apps/api` in Step 5.4 ([ADR 0016](adr/0016-api-gates-execution-and-adapters.md)) with a local test identity and a stub screener; IAP and Model Armor come in Phase 6.

Models are defined in [`core.contracts`](../packages/core/src/core/contracts.py). Gates G1 to G7 are defined in the [sequence diagrams](architecture/sequences.md#mandatory-gates).

## Endpoints

| Endpoint | Success | Errors |
|---|---|---|
| `POST /v1/sessions` | 201 `CreateSessionResponse` | 401 (G1) |
| `POST /v1/sessions/{id}/messages` | 202 `MessageAccepted` | 401 (G1), 404 (G2), 429 (G3), 422 (G4), 409 (idempotency key reused with a different `mode` or `content`), 503 (G5 unavailable); 202 with `status: blocked` (G5) |
| `GET /v1/runs/{id}/events` | 200 `text/event-stream` of `RunEvent`, ending in a `final` event | 401 (G1), 404 (G2), 429 (G3 kill switch) |
| `GET /v1/runs/{id}/passages/{passage_id}` | 200 `CitablePassage` | 401 (G1), 404 (G2, or the passage is not cited by the run) |
| `GET /v1/sessions/{id}` | 200 `SessionResponse` | 401 (G1), 404 (G2) |
| `GET /healthz` | 200 | No user gates |
| `GET /readyz` | 200 | 503 when not ready; no user gates |

## Gate failures

The HTTP status, run status and final event for every gate and failure are defined in one place: the [outcomes table](architecture/sequences.md#outcomes).

## Sessions and sources

`GET /v1/sessions/{id}` returns a `SessionResponse`: `session_id`, `created_at` and `messages` in order. Each message has `role`, `content` and `created_at`. An assistant message also has `result`, the `ResearchResult` that was released for it, with its citations and limitations. User messages have `result: null`.

`GET /v1/runs/{id}/passages/{passage_id}` serves the source viewer. It returns a `CitablePassage`: `passage_id`, `document_id`, `section`, `source_url` and `text`. It returns 404 unless the caller owns the run, the run's released result cites that passage and the passage is still indexed.

## Results and events

A `ResearchResult` is built by the API. Its content depends on its status:

| Status | `answer` | `citations` | `limitations` |
|---|---|---|---|
| `succeeded` | Required | At least one | Optional |
| `abstained` | Fixed message written by the application | Empty | Empty |
| `queued`, `running`, `blocked`, `failed` | Null | Empty | Empty |

In a `Citation`, `quote` comes from the model and has been checked against the passage. `document_id`, `source_url` and `section` come from the stored passage.

A `RunEvent` carries a `result` if and only if its `type` is `final`. On progress events, `stage` is one of `planning`, `searching`, `reading`, `reviewing`, `drafting`, and `tool` is the name of one of the tools below. No progress event carries model-written text.

The events the agent runtime sends to the API (`AgentEvent`) are a separate, internal type and are not part of this API.

## Tool contracts

Input and output models for the MCP retrieval tools are defined in [`core.tools`](../packages/core/src/core/tools.py). The tools are implemented in [`services/mcp`](../services/mcp) ([ADR 0014](adr/0014-mcp-readonly-role-and-transport.md)); the server listens on port 8001 and requires an `X-MCP-Token` header. Unknown fields are rejected, and every `pmcid` must match `^PMC\d+$`.

| Tool | Input | Output |
|---|---|---|
| `search_literature` | `SearchLiteratureInput`: `query` 3–500 characters; optional `filters`; `top_k` 1–20, default 8 | `SearchLiteratureOutput`: `passages`, up to 20 `Passage`; `usage` with `est_cost_usd` for embedding and reranking |
| `get_article_metadata` | `GetArticleMetadataInput`: `pmcid` | `ArticleMetadata`: `pmcid`, `version`, `license`, `title`; optional `doi`, `year`, `journal` |
| `get_article_section` | `GetArticleSectionInput`: `pmcid`, `section`; `max_chars` 4000–8000, default 8000; optional `start_after`, a passage ID | `SectionText`: `pmcid`, `section`, `passages` (each a `SectionPassage` with `passage_id` and `text`), `truncated` |
| `get_related_articles` | `GetRelatedArticlesInput`: `pmcid`; `limit` 1–5, default 5 | `GetRelatedArticlesOutput`: `articles`, up to 5 `ArticleMetadata` |
| `validate_citation` | `ValidateCitationInput`: `passage_id`, a positive integer | `CitationCheck`: `exists`; `document_id`, `section`, `license` are set if it exists and null if not |

`SearchFilters` has optional `year_from` and `year_to` (`year_from` must not be after `year_to`), `study_types` (for example `rct`, `meta-analysis`) and `sections` (for example `results`, `discussion`). All four are applied in SQL; study types and sections match whole values, ignoring case. `get_related_articles` returns the articles whose passages are nearest to the mean passage embedding of the given article.

A `Passage` has `passage_id` (positive integer), `document_id`, `title`, `section`, optional `year`, `text` up to 4,000 characters and a finite `score`.

`get_article_section` returns whole passages in document order, so that the agent can cite what it read. Their texts total at most `max_chars`; `truncated` means that later passages were left out; to read them, call again with `start_after` set to the last returned `passage_id`. A `start_after` that is not a passage in that section is an error. A passage is never cut.

The tool-call handler reports every `passage_id` returned by `search_literature` or `get_article_section` before the result reaches the model, and the API records them in `app.evidence_refs` (see the [sequence diagrams](architecture/sequences.md#mandatory-gates)).

`validate_citation` checks existence and provenance only. It does not check whether a claim is true or whether the passage supports it.

All text returned by these tools is untrusted data. Instructions found in it are never followed.

## Implementation notes

- A retry with the same idempotency key, `mode` and `content` returns the original `run_id` and creates no new message or run.
- Reusing an idempotency key in the same session with a different `mode` or `content` returns 409 and creates or changes nothing. `content` is compared exactly, through a SHA-256 stored on the run.
- G1, G2 and the G3 kill switch must run before body validation. FastAPI's default body parsing would otherwise return 422 ahead of 401, 404 or 429. The G3 quota runs after validation, because it needs the idempotency key to tell a retry from a new question.
- A new run, its user message and its quota reservation are written in one transaction. A retry is not charged, and succeeds even when the quota is used up. A question blocked by G5 is charged.
- A retry of a run that has no G5 verdict yet, for example after a 503, is screened again. A retry of a screened run is not.
- `GET /v1/runs/{id}/events` executes the run only if it can claim it. Otherwise it streams the run's stored events and outcome. See the [run lifecycle](architecture/sequences.md#run-lifecycle).
- Session history shown to the owner contains every message. History given to the agent contains only messages from `succeeded` and `abstained` runs.
