# 0006: Separate knowledge and app schemas; embedding dimension 1536

## Status

Accepted

## Date

2026-12-15

## Context

One PostgreSQL database holds both the retrieval corpus and application state ([ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md)). They have different writers and different sensitivity. Ingestion writes the corpus. The API writes users, conversations, runs, quotas and audit records. The MCP retrieval service needs the corpus only, and it handles model-chosen tool arguments and untrusted retrieved text, so it should not be able to read or change user data.

The embedding column also needs a fixed dimension before the schema can be written. pgvector's HNSW index supports up to 2,000 dimensions for the `vector` type.

The schema is drafted in [`001_init.sql`](../../db/migrations/001_init.sql). It is applied by the runner in [ADR 0009](0009-migration-runner.md); the BM25 index is in `002_bm25.sql`.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **One schema** | Least setup | Access has to be granted table by table; a broad grant exposes user data to MCP |
| **Two schemas in one database** | Access boundary follows the schema; one instance, backup and migration path | Both share capacity and failures; the boundary depends on roles being configured correctly |
| **Two databases** | Stronger separation | Two connections and migration paths, and no ordinary joins across them, for little gain at this scale |

## Decision

Use two schemas in one database:

- `knowledge`: documents, passages, synonyms and ingestion rejections.
- `app`: users, sessions, messages, summaries, runs, run events, evidence references, audit records, per-user and overall usage, and operator controls (the kill switch).

**MCP gets read-only access to `knowledge` only**, and no access to `app`. The API owns `app` and reads `knowledge` for citation validation (gate G6). The role and grants that enforce this are in `005_mcp_role.sql`, with an integration test ([ADR 0014](0014-mcp-readonly-role-and-transport.md)); the API's own role for `app` is still to be implemented.

Passage embeddings are stored as `vector(1536)`, which is within the 2,000-dimension HNSW limit, so Phase 4 can index the column without reducing precision or changing its type. Resolved 2026-12-20: `gemini-embedding-001` accepts `output_dimensionality=1536` and returned 1536-length vectors in a real call ([ADR 0010](0010-embedding-model-gemini-embedding-001.md)).

## Consequences

### Positive

- The MCP service's database access can be stated and tested as one rule.
- Corpus reloads do not touch user data.
- The embedding column can take a standard HNSW index.

### Negative

- Roles, grants and default privileges must be maintained for two schemas.
- A model with more than 2,000 output dimensions must be configured to return fewer, or needs a different column type or index strategy.
- Changing the dimension later means altering the column, re-embedding every passage and rebuilding the index.

### Risks

- **Misconfigured grants.** A shared or over-privileged role removes the boundary without any application error. Mitigation: a separate MCP role, and an integration test that it cannot read `app` or write `knowledge`.
- **Embedding output size differs.** The chosen Google model may not return 1536 dimensions, by default or at all. Resolved: confirmed with a real call before embedding the corpus ([ADR 0010](0010-embedding-model-gemini-embedding-001.md)).
- **Dangling evidence references.** `app.evidence_refs.passage_id` has no foreign key, so re-ingestion can leave past runs pointing at passages that no longer exist. Mitigation: readers of run history must handle a missing passage.
- **`pg_textsearch` availability.** It is a preview extension, and its availability on Cloud SQL and any need for `shared_preload_libraries` are **[Confirm]**. `001_init.sql` does not create it; the Phase 4 index migration will, so its absence cannot block the schema. Fallback: the generated `fts` column with PostgreSQL full-text search ([ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md)).

## Evidence (fill in later)

- Output dimension of the pinned embedding model: 1536 confirmed on 2026-12-20 ([ADR 0010](0010-embedding-model-gemini-embedding-001.md)).
- `001_init.sql` applied to PostgreSQL 17 locally and on Cloud SQL.
- The MCP role can read `knowledge`, cannot write it and cannot read `app`.
- HNSW index build and query measurements from Phase 4.

## Revisit when

- The chosen embedding model cannot return 1536 dimensions, or retrieval evaluation favours another size.
- MCP needs to write data or read application state.
- Corpus and application load need to scale or be restored independently.
