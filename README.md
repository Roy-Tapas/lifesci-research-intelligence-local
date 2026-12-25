# LifeSci Research Intelligence

> **Research use only. Not medical advice.** See [DISCLAIMER.md](DISCLAIMER.md).

A cited-evidence assistant for GLP-1 and metabolic disease research. You ask a question; it searches a
small corpus of open-access (CC BY) trial papers, answers in a few paragraphs, and backs every claim
with a `[P<id>]` tag and a verbatim quote from the passage it came from. Citation checks, quotas and
input screening are enforced in application code (gates G1 to G7), not in prompts, and the answer is
blocked or abstained rather than shown when the evidence does not support it. This repository is Part A:
the local system, a Gradio UI, a FastAPI API, a Claude agent with research and review subagents, an MCP
retrieval service and Postgres with pgvector, all run with `docker compose`.

![The LifeSci Research Intelligence web app: a question about semaglutide weight loss at two years, a cited answer with [P132] and [P139] tags in the chat, and the Status panel listing the search, review and reading steps with their timings](docs/images/app-screenshot.png)

*Agentic mode answering a question about the STEP 5 trial, with citations*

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

Tested end to end on Windows with Docker Desktop, from a clean clone with a fresh database. Linux and
macOS are untested.

You need:

- Docker with Compose, and ports 5432, 7860 and 8000 free on 127.0.0.1 (stop any local Postgres or other
  stack first).
- An Anthropic API key.
- A Google Cloud project with the Vertex AI API enabled. Embeddings and the semantic ranker make small
  paid calls: one agent question cost $0.08 in testing, and loading the corpus makes about 50 embedding
  calls.
- Application Default Credentials: run `gcloud auth application-default login` once. Compose mounts that
  file into the containers read-only.
- Python 3.12 and [uv](https://docs.astral.sh/uv/), only if you want to run the tests.

**1. Configure `.env`**

```bash
cp .env.example .env
```

Edit `.env` (it is gitignored, never commit it) and set:

| Key | Value |
|---|---|
| `POSTGRES_PASSWORD` | any random string, for example `python -c "import secrets; print(secrets.token_hex(24))"` |
| `ANTHROPIC_API_KEY` | your key |
| `GCP_PROJECT_ID` | your Google Cloud project id |
| `MCP_TOKEN` | a random string (replace `CHANGE_ME`) |
| `MCP_DATABASE_URL` | replace `CHANGE_ME` in the URL with another random string (use hex, so it is URL-safe) |

Leave the other keys as they are. `DATABASE_URL` picks up `POSTGRES_PASSWORD` by itself, and Compose
points the containers at the `db` service, so `localhost` in these URLs is fine. Each container gets
only the variables it needs (not the whole `.env`); the agent's baseline mode reads the database through
the read-only role in `MCP_DATABASE_URL`, so the password step in step 4 matters for both.

**2. Start the stack**

```bash
docker compose up -d --build    # db, mcp, agent, api, ui; the first build takes a few minutes
```

All five services should report `healthy` in `docker compose ps`. The knowledge base is empty until
step 4, so do not ask questions yet.

**3. Download the corpus (50 open-access papers from Europe PMC)**

```bash
docker compose --profile ingest run --rm ingestion python -m ingestion.fetch
```

The first run also builds the ingestion image, so build output appears first; after that it prints
nothing until it finishes (about 50 minutes in the second clean-clone test, with no failures). When Europe PMC is slow or returning HTTP 500/503 errors it can
take over an hour (it did in testing). If it ends with `Failed to download: <n>` and a non-zero
exit code, run the same command again: it keeps the files it already has and fetches only the rest.
A line such as `Changed upstream since last recorded: 3` is informational: Europe PMC updated a paper
since the checksums in `data/raw/checksums.json` were recorded.

**4. Load it, then give the MCP service its database password**

```bash
docker compose --profile ingest run --rm ingestion
docker compose --profile ingest run --rm ingestion python -m retrieval.provision --apply
```

The first command creates the database schema and loads the papers (about 800 passages, about a minute). The
passage count can differ slightly from the 794 in the results below, because the papers change upstream.
The second sets the password of the read-only `lifesci_mcp` database role to the one in
`MCP_DATABASE_URL`. Without it the MCP service cannot sign in and questions fail.

**5. Ask a question**

Open http://127.0.0.1:7860, click "STEP 5 weight loss" and send it in agentic mode. A good run takes
20 to 60 seconds and ends with an answer citing a `[P<id>]` passage. The API is on
http://127.0.0.1:8000. MCP and the agent are not published.

Notes:

- `compose.yaml` mounts the ADC file from `%APPDATA%\gcloud\application_default_credentials.json`
  (Windows). On Linux or macOS change that path to `~/.config/gcloud/application_default_credentials.json`.
- Compose sets `API_LOCAL_IDENTITY=1`, a local-only test identity header
  ([ADR 0005](docs/adr/0005-user-identity-propagation.md)). Do not expose this stack to a network.
- Model Armor screening (G5, G7) is a local stub until Part B. Per-user and global daily quotas are set
  higher than the code defaults in `compose.yaml` for local use.
- Tests: `uv sync` then `uv run pytest -q` (no paid calls; the services are mocked). With the stack up and
  the papers loaded, 1002 passed and 1 skipped in about 6.5 minutes on a clean clone. Without the
  papers and a database, the tests that need them are skipped (858 passed, 145 skipped).
- To stop and wipe everything: `docker compose down -v`.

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
