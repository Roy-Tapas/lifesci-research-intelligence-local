# 0013: pgvector on Postgres versus alternatives

## Status

Accepted

## Date

2026-12-20

## Context

Dense search needs a vector index. [ADR 0006](0006-knowledge-app-schemas-embedding-1536.md) stores passages in PostgreSQL 17 with pgvector (1536-dim embeddings, HNSW), and BM25 runs in the same database. Hybrid search fuses both with RRF in SQL ([ADR 0012](0012-hybrid-rrf-default-rerank-off.md)). Measured today: 794 passages; at this size the planner picks a sequential scan, and forced HNSW returns identical results to the exact scan (p95 21 ms against 48 ms) ([retrieval-v1](../results/retrieval-v1.md)). Vendor capabilities below are from general knowledge and not re-checked: **[Confirm]** before acting on them.

## Options considered

| Option | Strength | Weakness |
|---|---|---|
| **pgvector on Postgres (Cloud SQL / local)** | One store for vectors, BM25, metadata filters, app state; SQL fusion; same code locally and in the cloud; no extra service | Scale and recall tuning are our job; vector index memory competes with the database |
| Firestore vector search | Serverless, no servers to run | Separate from Postgres, so no SQL join or BM25 in one query; fusion would move into application code; feature limits **[Confirm]** |
| Dedicated vector DB (for example Pinecone) | Built for large scale and low latency; managed | New vendor and data copy to keep in sync; filters and BM25 fusion live outside Postgres; extra cost and data-handling review |
| AlloyDB for PostgreSQL | Postgres-compatible, so our SQL and pgvector usage carry over; stronger vector performance claims **[Confirm]** | Higher cost than Cloud SQL; still one database to operate |
| Vertex AI Vector Search | Managed, very large scale | Separate index to sync; metadata filtering and lexical search done elsewhere; deployment cost **[Confirm]** |

## Decision

Stay on **pgvector in Postgres**. At 794 passages the whole corpus fits trivially in memory and latency is 21 ms; a second store would add sync and operating cost without a measured benefit. Keeping vectors, BM25, filters and application data together keeps fusion and citation checks in one SQL path.

## Consequences

### Positive

- One database to secure, back up and test; local and cloud behave the same.
- Hybrid fusion and filters are plain SQL.

### Negative

- We must tune HNSW (`m`, `ef_search`) and watch memory as the corpus grows.
- Vector load shares resources with application traffic.

### Risks

- The HNSW index is not used at the current size, so its behaviour at scale is untested. Mitigation: re-run the retrieval eval and compare HNSW against exact scan whenever the corpus grows by an order of magnitude.

## Evidence

[retrieval-v1](../results/retrieval-v1.md): HNSW and exact scan give identical scores; p95 21 ms (HNSW), 48 ms (exact), 21 ms (hybrid). No measurements exist for any alternative.

## Revisit when (migration triggers)

Move only when a measured trigger is met:

- **Corpus size:** the passage count reaches roughly the low millions, or the HNSW index no longer fits in the database instance's memory **[Confirm threshold]**.
- **Latency:** dense or hybrid p95, measured on the cloud instance and excluding query embedding, stays above the retrieval budget after tuning `ef_search`, instance size and index parameters.
- **Ops need:** vector load degrades application queries, or we need scaling, availability or filtering features Postgres cannot give at acceptable cost.

First step if triggered: AlloyDB (same SQL and pgvector code). A separate vector store (Vertex AI Vector Search, Pinecone or Firestore) is considered only if AlloyDB also fails the trigger, because it forces fusion and filtering out of SQL.
