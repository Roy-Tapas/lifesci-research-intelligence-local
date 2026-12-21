# 0012: Hybrid RRF as default retrieval, rerank off

## Status

Accepted

## Date

2026-12-20

## Context

Retrieval can use dense search, BM25, their fusion by Reciprocal Rank Fusion (RRF), and an optional rerank of the fused candidates ([ADR 0011](0011-vertex-ai-semantic-ranker.md)). We measured all five configurations on `golden_v1` (k = 10, 794 passages, 34 scored questions; 6 abstain-type questions have no expected passage). Full tables: [retrieval-v1](../results/retrieval-v1.md).

## Options considered

| Option | Strength | Weakness |
|---|---|---|
| Dense only | Highest Recall@10 of the cheap options (0.838) | Lower MRR (0.445) and nDCG (0.500) than hybrid; no exact-term matching |
| BM25 only | Fastest (8 ms p95) | Lowest Recall (0.735); `filtered` Recall 0.200 |
| **Hybrid RRF** | Best MRR (0.540) and nDCG (0.563) at 21 ms p95 | Recall 0.794, below dense |
| Hybrid + rerank | Recall back to 0.838; best `filtered` (0.800) | MRR 0.518 and nDCG 0.556 are not better than hybrid; p95 about 2009 ms |

## Decision

Use **hybrid RRF without rerank** as the default retrieval path. Rerank stays implemented and switchable, but off. Reason: it gives the best ranking quality of the measured options at about 20 ms, while rerank adds about 100 times the latency, a paid network call and an `@latest` model that can change results, for no gain on MRR or nDCG.

## Consequences

### Positive

- Low, predictable latency and no extra per-query cost beyond the query embedding.
- No dependency on the ranking API on the default path.

### Negative

- Recall@10 is 4 points below dense and rerank (0.794 against 0.838), about one or two questions.
- `filtered` questions score 0.500 with hybrid against 0.800 with rerank.

### Risks

- **Noise.** One question is about 3 points of Recall; `disagreement` and `adversarial` have one question each. Differences of a few points are within noise, so this ranking is a default, not a proven ordering. Mitigation: revisit triggers below.
- **Relevance judged by text match** against the expected quote and PMCID; a correct passage without the quote counts as a miss.
- Latency figures are from one machine and one run each, and exclude the query embedding call (roughly 0.3 to 1.3 s).

## Evidence

[retrieval-v1](../results/retrieval-v1.md), 2026-12-20.

| Configuration | Recall@10 | MRR | nDCG@10 | p95 |
|---|---|---|---|---|
| Dense (HNSW) | 0.838 | 0.445 | 0.500 | 21 ms |
| Dense (exact) | 0.838 | 0.445 | 0.500 | 48 ms |
| BM25 | 0.735 | 0.457 | 0.488 | 8 ms |
| Hybrid RRF | 0.794 | 0.540 | 0.563 | 21 ms |
| Hybrid + rerank | 0.838 | 0.518 | 0.556 | 2009 ms |

## Revisit when

- The golden set grows well beyond 34 scored questions, enough to separate differences of a few points.
- A different reranker (another model, a self-hosted cross-encoder, or a regional endpoint) is tried, or Google changes `semantic-ranker-default@latest`.
- Rerank shows a clear MRR or nDCG gain, or `filtered` questions matter more in real use.
- The latency budget allows about 2 s for retrieval, or corpus growth lowers hybrid quality.
