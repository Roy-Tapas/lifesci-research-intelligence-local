# Retrieval results on golden_v1 (k = 10)

Measured 2026-12-20 on the local corpus (794 passages) with `python -m evals.run_retrieval`. 40 golden questions: 34 scored, 6 skipped because they have no expected passage (`no_answer` and similar abstain cases). Embeddings: `gemini-embedding-001`, 1536 dims ([ADR 0010](../adr/0010-embedding-model-gemini-embedding-001.md)). Reranker: `semantic-ranker-default@latest` over 40 hybrid candidates ([ADR 0011](../adr/0011-vertex-ai-semantic-ranker.md)). Per-question CSVs are written to `evals/results/` (gitignored).

## Overall

| Configuration | Recall@10 | MRR | nDCG@10 | p95 latency |
|---|---|---|---|---|
| Dense (HNSW) | 0.838 | 0.445 | 0.500 | 21 ms |
| Dense (exact scan) | 0.838 | 0.445 | 0.500 | 48 ms |
| BM25 | 0.735 | 0.457 | 0.488 | 8 ms |
| Hybrid RRF | 0.794 | 0.540 | 0.563 | 21 ms |
| Hybrid + rerank | 0.838 | 0.518 | 0.556 | 2009 ms |

## Recall@10 by question category

Scored questions per category are in brackets.

| Category | Dense (HNSW) | Dense (exact) | BM25 | Hybrid RRF | Hybrid + rerank |
|---|---|---|---|---|---|
| outcome (10) | 0.900 | 0.900 | 0.900 | 0.900 | 0.900 |
| comparison (6) | 0.667 | 0.667 | 0.583 | 0.667 | 0.667 |
| filtered (5) | 0.700 | 0.700 | 0.200 | 0.500 | 0.800 |
| disagreement (1) | 1.000 | 1.000 | 0.500 | 0.500 | 0.500 |
| exact_terms (5) | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| evidence_gap (6) | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| adversarial (1) | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| no_answer (0) | - | - | - | - | - |

## Reading the table in plain English

- **Dense search is the strongest single method here for finding the right passage somewhere in the top 10** (Recall 0.838). BM25 alone misses more (0.735), mostly on the `filtered` questions (0.200).
- **Hybrid RRF puts the right passage nearer the top**: its MRR (0.540) and nDCG (0.563) are the best in the table, even though its Recall (0.794) is a little below dense. Fusion helps ranking order more than coverage.
- **The reranker brought Recall back to the dense level (0.838) and gave the best `filtered` score (0.800), but did not beat plain hybrid on MRR or nDCG** (0.518 and 0.556 against 0.540 and 0.563). On this set it did not clearly pay for itself.
- **It is about 100 times slower.** p95 is about 2 seconds against about 20 ms, because it is a network call to a Google service. One call with 40 records took 1898 ms in the demo, and that call also set up the client.
- **HNSW and the exact scan return the same results** (identical scores), so the approximate index loses nothing at this size. The exact scan is slower here (48 ms against 21 ms), though both are tiny.

## Read with care

- **Small sample.** 34 scored questions. One question is about 3 points of Recall, and `disagreement` and `adversarial` have one question each. Differences of a few points between configurations are within noise; do not read a ranking into them.
- **The default planner never uses HNSW on this corpus.** With 794 rows Postgres chooses a sequential scan. The "Dense (HNSW)" row forces the index (`enable_seqscan` off), checked with `EXPLAIN` before each run. The dense branch inside hybrid, and the production `search()` path, use the default plan and so are exact scans at this size. This will change as the corpus grows.
- **Latency is search time with a warm query embedding.** Dense and hybrid add the embedding call at run time. Its p95 was 273 ms in the full run and 1255 ms in a second run of the dense mode, so expect roughly 0.3 to 1.3 s on top. The reranked path then adds about 2 s. A first attempt at the Dense (HNSW) row included cold embedding calls (273 ms); this table uses the re-run with an untimed warm-up. Latencies are from one machine, one run each.
- **The `filtered` category** is scored without passing any `year_from` filter, so it measures plain retrieval on those questions, not filter behaviour.
- **Relevance is judged by text match** against the expected quote and PMCID (see the module docstring in `evals/src/evals/run_retrieval.py`), so a correct passage that does not contain the quote counts as a miss.

## Reproduce

```
uv run python -m evals.run_retrieval --k 10 --report <file> --demo "Wegovy cardiovascular outcomes"
```

This makes paid Vertex AI calls (about 45 query embeddings, plus 41 ranking requests with `--demo`).
