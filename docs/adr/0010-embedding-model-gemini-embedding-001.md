# 0010: Embedding model `gemini-embedding-001` at 1536 dimensions

## Status

Accepted

## Date

2026-12-20

## Context

Passages are stored as `vector(1536)` ([ADR 0006](0006-knowledge-app-schemas-embedding-1536.md)), which left "confirm Google embedding output size in Phase 4" open. [ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md) left the model choice **[Confirm]**. Google's Vertex AI docs (read 2026-12-20, undated pages) say:

- Four text embedding models are listed: `gemini-embedding-001` (up to 3072 dims, 2048-token input), `gemini-embedding-2` (up to 3072 dims, 8192-token input, multimodal), `text-embedding-005` and `text-multilingual-embedding-002` (up to 768 dims). No model is labelled "recommended". Every code sample uses `gemini-embedding-001`, and the docs give no task-type, dimension or SDK details for `gemini-embedding-2`.
- Request limits conflict: the `embed_content` limits section allows 250 texts per request, while the REST `predict` section says one text per request for `gemini-embedding-001`. A request is also capped at 20,000 tokens (400 error beyond that), and each text over 2,048 tokens is silently truncated.
- `output_dimensionality` is documented as "up to 3072", with output truncated to the size given. 1536 is not named. Only the full-size vectors are documented as normalised.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **`gemini-embedding-001`, 1536 dims** | Documented in every sample; fits the schema and the HNSW limit; Google-managed | Truncated vectors need our own normalisation; 1536 not named in the docs |
| **`gemini-embedding-2`** | Newer, 8192-token input | Docs give no retrieval-specific details; multimodal features unneeded; unproven here |
| **`text-embedding-005` (768 dims)** | Smaller vectors | Needs a schema change from 1536; older |
| **Local biomedical model** | No per-call cost, no data leaves the machine | Needs hosting and a new index; no evidence it is better |

## Decision

Use `gemini-embedding-001` with `output_dimensionality=1536`. Documents use task type `RETRIEVAL_DOCUMENT` and queries use `RETRIEVAL_QUERY`. The client (`retrieval.embed`) L2-normalises every vector itself and raises if a vector's length is not `EMBED_DIM`. Requests are batched to at most 250 texts and about 15,000 estimated tokens (words × 1.3). Calls retry on 429 and 5xx with delays of 5, 15 and 30 seconds. Model, dimension, project and location come from `EMBED_MODEL`, `EMBED_DIM`, `GCP_PROJECT_ID` and `EMBED_LOCATION` (default `us-central1`); authentication uses Application Default Credentials.

## Consequences

### Positive

- The schema stays as designed, with no column change.
- Switching model or dimension is a configuration change plus a re-embed.

### Negative

- Every stored vector depends on the model and dimension, so a change means re-embedding the corpus and rebuilding the index.
- Embedding calls cost money and need Google credentials.

### Risks

- **Docs and behaviour differ on the batch limit.** Mitigation: batch by both text count and token budget, and rely on the retry and length checks.
- **Silent truncation above 2,048 tokens.** Mitigation: chunks are about 600 tokens by design (maximum seen 647).
- **Regional or quota changes.** Mitigation: `EMBED_LOCATION` is configurable.

## Evidence (fill in later)

- 2026-12-20, one real call from the dev machine in `us-central1`: `embed_query("semaglutide weight loss")` returned a vector of length 1536, so 1536 is accepted. Cosine similarity to a STEP 5 semaglutide passage was 0.7335; to an unrelated passage about a bridge it was 0.4519.
- Retrieval quality against `golden_v1` is not yet measured.

## Revisit when

- Retrieval evaluation on `golden_v1` shows another model or dimension performs clearly better, for example `gemini-embedding-2`.
- Google documents `gemini-embedding-2` retrieval settings, or deprecates `gemini-embedding-001`.
- Embedding cost or quota becomes a problem at corpus scale.
