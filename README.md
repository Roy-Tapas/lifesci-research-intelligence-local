# LifeSci Research Intelligence

> **Research use only. Not medical advice.** See [DISCLAIMER.md](DISCLAIMER.md).

A cited-evidence assistant for GLP-1 and metabolic disease research. You ask a question; it searches a
small corpus of open-access (CC BY) trial papers, answers in a few paragraphs, and backs every claim
with a `[P<id>]` tag and a verbatim quote from the passage it came from. Citation checks, quotas and
input screening are enforced in application code (gates G1 to G7), not in prompts, and the answer is
blocked or abstained rather than shown when the evidence does not support it. This repository is Part A:
the local system, a Gradio UI, a FastAPI API, a Claude agent with research and review subagents, an MCP
retrieval service and Postgres with pgvector, all run with `docker compose`.

## Architecture

```mermaid
flowchart LR
    U[User] --> UI[Gradio UI<br/>thin client]
    UI -- HTTP + SSE --> API[FastAPI API<br/>gates G1-G7, quotas, runs]
    API -- HTTP --> AG[Agent service<br/>supervisor + research + review subagents]
    AG -- MCP, token --> MCP[MCP service<br/>5 read-only tools]
    MCP -- read-only role --> DB[(Postgres + pgvector<br/>knowledge / app schemas)]
    API -- app schema --> DB
    AG -. Anthropic API .-> LLM[Claude]
    MCP -. Vertex AI .-> EMB[Embeddings + ranker]
    API -. citation, quote and number checks .-> G6{{G6}}
```

The UI never calls the database or the model. Retrieved text is treated as untrusted data. Boundaries
and decisions are in the [ADRs](#documentation).

## Results

All numbers come from the 40-question `golden_v1` set and a 50-paper corpus (794 passages). They are
small-sample results: read them as a smoke test, not a benchmark.

**Retrieval** (k = 10, 34 scored questions; full tables in [retrieval-v1](docs/results/retrieval-v1.md)):

| Configuration | Recall@10 | MRR | nDCG@10 | p95 latency |
|---|---|---|---|---|
| Dense (HNSW) | 0.838 | 0.445 | 0.500 | 21 ms |
| BM25 | 0.735 | 0.457 | 0.488 | 8 ms |
| Hybrid RRF (default) | 0.794 | 0.540 | 0.563 | 21 ms |
| Hybrid + rerank | 0.838 | 0.518 | 0.556 | 2009 ms |

**Baseline vs agent** (10 questions, one run each; full per-question tables, blocked runs and the
comparison-05 answer in [baseline-vs-agent-v1](docs/results/baseline-vs-agent-v1.md)):

| Measure | Baseline (no retry) | Baseline (one retry) | Agent |
|---|---|---|---|
| Answerable questions answered correctly | 0/7 | 2/7 | 7/7 |
| Correct abstentions (3 questions) | 2/3 | 1/3 | 1/3 |
| Blocked by gate G6 | 7 | 5 | 0 |
| Cost per answer | $0.027 | $0.048 | $0.136 |
| **Cost per correct answer** | **$0.135** | **$0.159** | **$0.170** |
| Latency p50 / p95 | 6 s / 9 s | 8 s / 16 s | 32 s / 65 s |

Most of the baseline's gap is gate G6 rejecting answers whose quotes do not carry the numbers they
cite, so it partly measures how well each mode meets that rule, not only answer quality. The agent
also answers two no-evidence questions with hedged, tangential citations instead of abstaining
([backlog 26](docs/backlog-phase2-review.md)).

## Quick start

Needs Docker with Compose, an Anthropic API key and a Google Cloud project with Vertex AI enabled
(embeddings and the semantic ranker make small paid calls). Local development uses Application Default
Credentials: run `gcloud auth application-default login` first.

```bash
cp .env.example .env            # then fill in the values; .env is gitignored, never commit it
docker compose up -d --build    # db, mcp, agent, api, ui
docker compose --profile ingest run --rm ingestion python -m ingestion.fetch   # download the corpus
docker compose --profile ingest run --rm ingestion                              # load it
```

Open http://127.0.0.1:7860. The API is on http://127.0.0.1:8000. MCP and the agent are not published.

Notes:

- `compose.yaml` mounts the ADC file from `%APPDATA%\gcloud\application_default_credentials.json`
  (Windows). On Linux or macOS change that path to `~/.config/gcloud/application_default_credentials.json`.
- Compose sets `API_LOCAL_IDENTITY=1`, a local-only test identity header
  ([ADR 0005](docs/adr/0005-user-identity-propagation.md)). Do not expose this stack to a network.
- Model Armor screening (G5, G7) is a local stub until Part B. Per-user and global daily quotas are set
  higher than the code defaults in `compose.yaml` for local use.
- Tests: `uv sync` then `uv run pytest -q` (no paid calls; the services are mocked).

## Documentation

- Design: [product brief](docs/product-brief.md), [architecture (C4)](docs/architecture/c4.md),
  [sequences](docs/architecture/sequences.md), [API](docs/api.md), [threat model](docs/threat-model.md),
  [acceptance criteria](docs/acceptance-criteria.md)
- Results: [docs/results](docs/results/): [retrieval](docs/results/retrieval-v1.md),
  [baseline](docs/results/baseline-v1.md), [baseline vs agent](docs/results/baseline-vs-agent-v1.md) and
  the raw JSON runs
- Write-ups: [docs/guide](docs/guide/) (placeholder)
- Decisions ([docs/adr](docs/adr/)):
  [0001 Agent SDK vs LangGraph](docs/adr/0001-claude-agent-sdk-vs-langgraph.md),
  [0003 build retrieval](docs/adr/0003-build-retrieval-vs-vertex-ai-search.md),
  [0005 identity](docs/adr/0005-user-identity-propagation.md),
  [0007 MCP server](docs/adr/0007-mcp-server-vs-direct-tool-calls.md),
  [0008 ports and adapters](docs/adr/0008-ports-and-adapters.md),
  [0012 hybrid RRF default](docs/adr/0012-hybrid-rrf-default-rerank-off.md),
  [0014 MCP read-only role](docs/adr/0014-mcp-readonly-role-and-transport.md),
  [0015 agent runtime](docs/adr/0015-agent-runtime-supervisor-subagents.md),
  [0016 API gates](docs/adr/0016-api-gates-execution-and-adapters.md),
  [0017 Gradio UI](docs/adr/0017-gradio-ui-thin-client.md),
  [0018 containers and credentials](docs/adr/0018-container-layout-and-local-credentials.md)
  (all ADRs are in the folder)
- The original design blueprint is private and is not part of this repository. Where documents refer to
  it, the ADRs record the decisions that matter.

## How this was built

I set the architecture and the standards (boundaries, mandatory controls in code, a test for every
function, an ADR for every decision), reviewed every plan before it ran, and decided each fix. Claude
Code wrote the code under my direction. The paid comparison runs, the quote and citation gates and the
fixes that came out of failed runs are all in the commit history and the ADRs.

## Data and licences

The corpus is 50 articles from PubMed Central, all under CC BY, listed with their licences in
[`evals/corpus_manifest_v1.json`](evals/corpus_manifest_v1.json). The licence of each article comes from
Europe PMC metadata, and I checked 10 of the 50 by hand (the manifest marks them with
`license_spot_checked`). Check the remaining ones before you reuse the text. Article files are not
included: the ingestion job downloads them. Quotes in the golden set come from those articles. Code is
under the [MIT License](LICENSE).
