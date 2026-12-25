# LifeSci Research Intelligence

> **Research use only. Not medical advice.** See [DISCLAIMER.md](DISCLAIMER.md).

LifeSci answers questions about GLP-1 and metabolic disease research from a small set of open-access trial papers, and shows the exact passage behind each citation.

- **Answers are checked by code, not only by prompts.** If the citation checks fail, the answer is blocked instead of shown.
- **An agent does the research.** One Claude subagent searches the papers, and another reviews the draft.
- **It is measured against a simpler baseline.** On 10 test questions, the agent answered 7 of 7 answerable ones correctly and the baseline, even with one retry, answered 2 of 7. Both are weak at declining questions the papers can't answer.

This repository is the local version, which runs with Docker Compose. User identity and the safety screening gates are local stand-ins. A Google Cloud deployment is in progress.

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
    AG -. "baseline mode: read-only role" .-> DB
    API -- "app schema; reads passages for G6" --> DB
    AG -. Anthropic API .-> LLM[Claude]
    MCP -. "query embedding" .-> EMB[Google Vertex AI<br/>embeddings]
    AG -. "baseline mode: query embedding" .-> EMB
    API -. citation, quote and number checks .-> G6{{G6}}
```

The UI never calls the database or the model. Retrieved text is treated as untrusted data. Baseline mode
runs inside the agent service, so that service also holds a read-only database connection and calls
Google for the embedding (agentic mode reaches both only through the MCP service). The Vertex AI
semantic ranker is off by default, and neither the MCP service nor baseline mode calls it; only the
retrieval evaluation turns it on (`RERANK=on`). Boundaries and decisions are in the
[ADRs](#documentation).

## How answers are checked

Every answer has `[P<id>]` tags, each backed by a verbatim quote from the passage it cites. The controls
(gates G1 to G7, including quotas and the citation checks) are enforced in application code, not in
prompts.

An answer is blocked, not shown, when its citation checks fail (gate G6). There are four reasons:

- a cited passage was not retrieved;
- a quote is not a verbatim excerpt of at least 40 characters and 6 words;
- the tags and the citations do not match;
- a number in a tagged sentence is not in its quote.

The model may also abstain when it finds no evidence.

The input and output screening gates, G5 and G7, are local stand-ins that only match a fixed marker
text. They are not a content filter until the cloud deployment replaces them with Model Armor. This
repository is Part A, the local system.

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

The p95 latency is search time only. For the dense and hybrid rows it excludes the query-embedding call
(the timed runs used a warm embedding cache). That call had a p95 of 273 ms in the full run and 1255 ms
in a second run, so add roughly 0.3 to 1.3 s for an end-to-end search. The rerank row includes its call
to the ranking service.

**Baseline vs agent** (10 questions, one run each; full per-question tables, blocked runs and the
comparison-05 answer in [baseline-vs-agent-v1](docs/results/baseline-vs-agent-v1.md)):

| Measure | Baseline (no retry) | Baseline (one retry) | Agent |
|---|---|---|---|
| Answerable questions answered correctly | 0/7 | 2/7 | 7/7 |
| Correct abstentions (3 questions) | 2/3 | 1/3 | 1/3 |
| Blocked by gate G6 | 7 | 5 | 0 |
| Cost per answer | $0.027 | $0.048 | $0.136 |
| **Cost per correct result** (answers and correct refusals) | **$0.135** | **$0.159** | **$0.170** |
| Latency p50 / p95 | 6 s / 9 s | 8 s / 16 s | 32 s / 65 s |

*Cost per correct result* is the total cost of all runs in that mode, including blocked and failed
ones, divided by the number of correct results. A result is correct when an answerable question is
answered with at least one expected paper cited, or when a question that should not be answered ends as
an abstention. A blocked run is never correct.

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
- An Anthropic API key. Every model call, in both modes, is billed by Anthropic: one agentic question
  cost $0.08 to $0.09 in testing ($0.083 and $0.088 in two clean-clone runs).
- A Google Cloud project with the Vertex AI API enabled, used only for text embeddings. Loading the
  corpus makes about 50 embedding calls, and each question embeds its query once or more. By the code's
  own estimate (about $0.00015 per 1,000 input tokens) that is a fraction of a cent per question. The
  semantic ranker is off by default and the services do not call it.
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
passage count can differ slightly from the 794 in the results above, because the papers change upstream.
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

This is an AI-assisted build. I set the goals and constraints, approved the plans, and decided what to build, measure and fix. Claude Code wrote the code under my direction, and I used Claude to help review plans. The main decisions are recorded in the ADRs.

## Data and licences

The corpus is 50 articles from PubMed Central, all under CC BY, listed with their licences in
[`evals/corpus_manifest_v1.json`](evals/corpus_manifest_v1.json). The licence of each article comes from
Europe PMC metadata, and I checked 10 of the 50 by hand (the manifest marks them with
`license_spot_checked`). Check the remaining ones before you reuse the text. Article files are not
included: the ingestion job downloads them. Quotes in the golden set come from those articles. Code is
under the [MIT License](LICENSE).
