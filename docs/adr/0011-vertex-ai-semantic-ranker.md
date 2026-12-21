# 0011: Optional reranking with the Vertex AI ranking API

## Status

Accepted

## Date

2026-12-20

## Context

Hybrid search ([ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md)) merges dense and BM25 candidates with RRF. A cross-encoder style reranker can reorder a wider candidate set using the question and each passage together. Google's ranking API (Discovery Engine `RankService`) is the managed option. Google's ranking guide and quotas page (read 2026-12-20) say:

- Requests go to `projects/{project}/locations/global/rankingConfigs/default_ranking_config`. Every sample uses `global`; the pages say nothing about regional endpoints or data residency.
- Models listed: `semantic-ranker-default-005` (labelled "latest default", released 2026-09-01), `semantic-ranker-fast-005`, the 004 pair, `semantic-ranker-default-003` and `-002`. The pages do not use the word "recommended". If no model is named, `semantic-ranker-default@latest` is used and tracks the newest default.
- Up to **1000 records per request**. Each record may carry a title and content; 005 and 004 read 1024 tokens per record, 003 and older 512, and longer text is truncated. An earlier search snippet quoted 200 records per request, but the guide itself says 1000. No total-token limit is stated.
- Quota: 500 ranking requests per minute per project.
- No price is stated on either page. **[Confirm]** against the Google Cloud pricing page before production use.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Vertex AI ranking API, `semantic-ranker-default@latest`** | Managed, no hosting, stateless, 1000 records | Network call (about 2 s measured), global location only as documented, price unconfirmed, `@latest` can change results without a code change |
| **Pinned model (`semantic-ranker-default-005`)** | Stable results | Needs a change when the model is retired |
| **`semantic-ranker-fast-005`** | Lower latency (claimed) | Not measured here |
| **Local cross-encoder** | No per-call cost, data stays local | Hosting and a model choice to evaluate |
| **No reranker** | Simplest, about 20 ms | Gives up the `filtered` gain seen in the evaluation |

## Decision

Add `retrieval.rerank` using `RankServiceClient` with the `default_ranking_config` in location `global` and model `semantic-ranker-default@latest` (override with `RERANK_MODEL`). Reranking is **off by default**. `RERANK=on|off` switches it and `RERANK_CANDIDATES` (default 40, range 1 to 1000) sets how many RRF candidates are sent. When on, `hybrid_search` takes that many candidates from each branch, merges with RRF, reranks the top N and keeps `k`. Calls retry on 429 and 5xx (1, 3 and 10 seconds, jittered). An id the ranker returns that we did not send raises `RerankError`. Authentication uses Application Default Credentials.

Data residency: `global` means question text and candidate passage text are processed by a global endpoint, not pinned to a region. The current corpus is public PMC text, so this is acceptable. **Do not enable reranking for private or regulated content, or for user questions that must stay in a region, without a residency review.** Candidate text is untrusted retrieved data and is sent only as ranking input, never as instructions.

## Consequences

### Positive

- One switch turns reranking on or off with no code change; the default behaviour is unchanged.
- Candidate count is tunable.

### Negative

- About 2 s of extra p95 latency per search.
- Another paid, networked dependency with its own quota (500 requests per minute).

### Risks

- **`@latest` drifts.** Mitigation: pin `RERANK_MODEL` to a dated model before relying on measured numbers.
- **Price unconfirmed.** Mitigation: confirm before enabling in production; the sweep used about 41 requests.
- **Global-only processing.** Mitigation: off by default; see the residency rule above.
- **Ranker outage or throttling.** Mitigation: retries; the caller can fall back to hybrid without rerank (not yet wired).

## Evidence (fill in later)

Measured 2026-12-20 on `golden_v1`, k=10, 34 scored questions ([full table](../results/retrieval-v1.md)):

| Configuration | Recall@10 | MRR | nDCG@10 | p95 |
|---|---|---|---|---|
| Hybrid RRF | 0.794 | 0.540 | 0.563 | 21 ms |
| Hybrid + rerank (40 candidates) | 0.838 | 0.518 | 0.556 | 2009 ms |

The reranker raised Recall@10 by about 0.04 (one or two expected passages) and gave 0.800 on `filtered` against 0.500, but lowered MRR and nDCG slightly. With 34 questions these differences are within noise. One rerank call with 40 records took 1898 ms.

## Revisit when

- A larger golden set shows a clear gain, or no gain, from reranking.
- Google publishes a price, a regional endpoint or a residency statement for the ranking API.
- Latency matters more than about 2 s, in which case try `semantic-ranker-fast-005` or fewer candidates.
- The model behind `@latest` changes the measured scores.
