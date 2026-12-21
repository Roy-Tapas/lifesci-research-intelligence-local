# 0003: Build hybrid retrieval instead of using Vertex AI Search

## Status

Accepted

## Date

2026-12-14

## Context

Every answer must cite passages that resolve to the index, keep study populations, methods, outcomes and limitations together, filter by date and study design, and resolve brand and generic names to the same drug. The corpus starts at 50 licensed full-text papers and grows to 200 (design blueprint (private), sections 4 and 7; [product brief](../product-brief.md)).

Google offers managed retrieval in Vertex AI Search and RAG Engine. Google has since renamed Vertex AI to Gemini Enterprise Agent Platform, and the current product names and features are **[Confirm]**. This is a portfolio project, and retrieval, provenance and evaluation are among the skills it is meant to show.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Own hybrid retrieval on Cloud SQL** | Full control of parsing, chunking, filtering, ranking and provenance; every stage measurable | Most code to write, tune and operate |
| **Vertex AI Search** | Fastest to stand up; managed indexing and ranking | Less control over chunking, ranking and passage IDs; hides the work the project aims to show |
| **RAG Engine** | Managed ingestion and retrieval with more configuration than search | Same concern to a lesser degree; another service to secure and pay for |

The managed options have not been prototyped, so their limits above are expectations, not test results **[Confirm]**.

## Decision

**Build retrieval ourselves** and expose it through the MCP service:

- Parse Europe PMC JATS XML with `lxml`, keeping sections and provenance. Store sources in Cloud Storage with checksums and versioned manifests.
- Store passages, metadata and application state in **PostgreSQL 17 with pgvector** (Cloud SQL in the cloud, Docker locally).
- Run dense search (HNSW) and lexical search (native BM25) with drug-name synonym expansion before both.
- Fuse results with reciprocal rank fusion, then rerank with the Agent Platform Ranking API. Reranking stays optional for simple queries.
- Use Agent Platform embeddings, with model and dimensions pinned (current model **[Confirm]**).

Initial tuning, to be changed by measurement: section-aware chunks of about 600 tokens with 100 overlap, 15 to 30 candidates per branch, 5 to 8 passages kept, RRF k of 60. All retrieved text is treated as untrusted data.

Retrieval sits behind a `KnowledgeRetriever.search` port, so a managed service could replace it without changing the agent or API.

## Consequences

### Positive

- Passage IDs, licences, checksums and pipeline versions are ours, so citations can be checked and ingestion reproduced.
- Lexical, dense and hybrid search can be compared on the same evaluation set.
- One database holds search data and application state, with SQL joins and filters.
- No dependence on a managed search product's ranking changes.

### Negative

- More build and maintenance effort, including parsing, synonyms and index tuning.
- We own relevance. Poor results are ours to diagnose.
- Cloud SQL runs continuously and is a standing cost.
- Embeddings and reranking still depend on Agent Platform, and reranking adds latency and cost.

### Risks

- **Native BM25.** `pg_textsearch` is a preview, and its availability on Cloud SQL is **[Confirm]**. Fallback: PostgreSQL full-text search.
- **Quota.** Our Claude quota requests on Agent Platform were denied ([ADR 0004](0004-claude-provider-vertex-vs-anthropic-api.md)). Quota for embeddings and ranking in the new project is **[Confirm]** and should be checked before ingestion work depends on it. Fallback: a local or biomedical embedding model, which would need a new index.
- **Missing the quality target.** Recall@10 of 85% may not be reached. Mitigation: build the labelled evaluation set early and tune one stage at a time.
- **Small corpus.** Approximate indexing may bring no benefit at this size. Mitigation: benchmark against an exact scan.

## Evidence (fill in later)

- Recall@10, MRR and nDCG for lexical, dense, hybrid and reranked retrieval.
- Exact scan against HNSW.
- Native BM25 against full-text search on drug and endpoint terms.
- Retrieval p95 latency and cost per query.
- Citation validity (target 100%) and reproducible ingestion from the manifest.

## Revisit when

- Quality targets are still missed after tuning; then run Vertex AI Search or RAG Engine on the same evaluation set.
- Operating the pipeline costs more effort than it teaches or delivers.
- The corpus or query load outgrows Cloud SQL, measured on recall, p95 latency, update throughput and cost. AlloyDB or a vector database would then be compared.
- Embedding or ranking access on Agent Platform is unavailable.
