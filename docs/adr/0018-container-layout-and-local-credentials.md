# 0018: Container layout and local credentials

## Status

Accepted

## Date

2026-12-20

## Context

Step 5.6 runs every service in a container: `db` (already there), `mcp`, `agent`, `api` and `ui`, plus a one-shot `ingestion` job. Services find each other by compose service name. Two things shape the images:

- The code finds files relative to its own source: migrations (`retrieval.migrate`, four levels up), the agent's skills folder and the synonym seed. An install into `site-packages` would break all three.
- The services need secrets (`.env`) and, for Vertex AI embeddings, Google application default credentials (ADC), which on this Windows computer is a user file under `%APPDATA%\gcloud`. None of this may end up in an image. [ADR 0005](0005-user-identity-propagation.md) allows the local test identity only through an explicit setting.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **One build context (repository root), whole tree copied, workspace packages installed editable** | Resource paths keep working; one `uv.lock`; simple | Each image carries the other services' source (a few hundred KB) |
| Copy only each service's own folders | Smaller images | uv needs every workspace member's `pyproject.toml`; resource paths need care |
| Non-editable install into site-packages | Smaller, conventional | Breaks the source-relative paths above |
| ADC copied or baked into an image | No mount needed | A user credential in an image layer |
| `env_file` for every service (first version) | Simple | Every service sees the whole `.env`, including values it does not use |
| Each service lists only the variables it reads (chosen) | Least privilege; a missing secret fails at start-up | A new setting needs a line in `compose.yaml` |

## Decision

**Images.** One Dockerfile per service in `deploy/docker/`, built from the repository root with `.dockerignore`. Each has two stages. The builder stage copies the pinned `uv` binary (`ghcr.io/astral-sh/uv:0.13.15`, the version of the lock file) onto `python:3.12-slim`, copies the tree to `/app` and runs `uv sync --frozen --no-dev --package <name>`. The runtime stage is the same `python:3.12-slim`, so the virtualenv's interpreter path is valid. It copies `/app` and runs as the non-root user `app` (uid 10001) with a writable home, which the agent's Claude Code subprocess needs. `.dockerignore` keeps `.env`, `.venv`, `data/raw`, `.git`, caches and credential files out of the context.

**Entrypoint.** `deploy/docker/entrypoint.sh` is shared. It maps the platform's `PORT` onto the variable each service reads (`API_PORT`, `UI_PORT`, `AGENT_PORT`, `MCP_PORT`), and, when `DB_HOST` is set, rewrites the host in `DATABASE_URL` and `MCP_DATABASE_URL` from `localhost` or `127.0.0.1` to that host, without printing them. This lets the same `.env` serve local runs and compose. Images set `<SVC>_HOST=0.0.0.0`. They contain no secret, no ADC file and no `API_LOCAL_IDENTITY`.

**Compose.** `mcp` waits for `db`, `agent` for `mcp`, `api` for `db` and `agent`, `ui` for `api`, each on a health check (`/healthz` for mcp, agent and api, which are unauthenticated and touch no data; `/` for the UI). `MCP_URL`, `AGENT_URL` and `API_URL` use service names; the API's `DATABASE_URL` is built in compose from `POSTGRES_PASSWORD`, because `env_file` does not expand `${...}`. `API_LOCAL_IDENTITY=1` is set only on `api`, in `compose.yaml`. Only the UI (7860) and API (8000) are published, on 127.0.0.1; MCP and the agent are reachable only inside the compose network, since the agent has no authentication of its own. `ingestion` is in the `ingest` profile and is run on demand.

**Credentials.** `mcp`, `agent`, `api` and `ui` have no `env_file`. Each lists only the variables its code reads, and required secrets use `${NAME:?message}` so a missing one stops `docker compose up` with a clear message. `mcp` gets `MCP_DATABASE_URL`, `MCP_TOKEN`, `GCP_PROJECT_ID` and `EMBED_*`, not the owner `DATABASE_URL`, `POSTGRES_PASSWORD` or `ANTHROPIC_API_KEY`. `api` gets `DATABASE_URL` (built from `POSTGRES_PASSWORD` in compose, which is not passed on by itself) and its `API_*` settings, not `MCP_DATABASE_URL` or `MCP_TOKEN`. The UI gets no secret. `agent` gets `ANTHROPIC_API_KEY`, `MCP_TOKEN` and `MCP_URL`, but never `POSTGRES_PASSWORD`, the owner URL or a variable named `MCP_DATABASE_URL`. Only `ingestion`, a one-shot job, still uses `env_file`. `deploy/tests/test_deploy_files.py` fails if a service gets a variable outside its list.

**Baseline mode keeps read-only database access.** Baseline mode runs inside the agent service: it searches Postgres and embeds the question through Vertex AI itself, using `retrieval.migrate.database_url()`, which reads `DATABASE_URL`. So the agent gets `DATABASE_URL` set from `${MCP_DATABASE_URL}`, the read-only `lifesci_mcp` role (it cannot write and cannot read the `app` schema), plus the ADC mount, `GCP_PROJECT_ID` and `EMBED_*`. The agent never holds the owner credentials. The remaining exposure is that a compromised agent process could read the knowledge schema directly, not only through the MCP tools. Removing it means moving baseline retrieval behind the MCP search tool (backlog item 28, due before the Cloud Run deployment). The ADC file is bind-mounted read-only at `/gcloud/adc.json` with `GOOGLE_APPLICATION_CREDENTIALS=/gcloud/adc.json` on `api`, `agent`, `mcp` and `ingestion` only, from `${APPDATA}/gcloud/application_default_credentials.json`.

## Consequences

### Positive

- The same source tree runs on the host and in a container; resource paths need no special cases.
- Images are safe to share: no secret, credential or test identity in any layer.
- `docker compose up -d --build` brings up an ordered, health-checked stack.

### Negative

- Every image holds the whole repository source.
- The compose file works on Windows only as written, because of `${APPDATA}`.
- `ingestion` still gets the whole `.env` through `env_file`.
- The agent keeps read-only database access and ADC for baseline mode (see above).
- The `ingestion` console script in `ingestion/__init__.py` is a stub; the job runs `python -m ingestion.pipeline`.

### Risks

- **ADC is a personal user credential.** It is mounted read-only into four containers on this machine only. Mitigation: never copied into an image (a test checks the Dockerfiles); Phase 6 replaces it with a service identity.
- **Host rewrite** matches `@localhost`, `@127.0.0.1` and `@host.docker.internal`. A URL in another shape keeps its host and fails at connection time.
- **Test identity.** Anyone who can reach the published API port can pick a user. Mitigation: it is bound to 127.0.0.1, and the API refuses the setting on Cloud Run.

## Evidence (fill in later)

- `docker compose ps` showed `db`, `mcp`, `agent`, `api` and `ui` healthy after `docker compose up -d --build`; ports 8001 and 8002 are not reachable from the host.
- In the `mcp` container, with the entrypoint's rewrite, the `lifesci_mcp` role connected to `db`.
- No `.env`, ADC or `*credentials*.json` file in any image; the agent image starts the bundled Claude Code CLI (version check only).
- `deploy/tests/test_deploy_files.py` checks the files. No question has been run through the containers yet.

## Revisit when

- The services deploy to Cloud Run (Phase 6): service identities replace ADC and `env_file`.
- Image size or build time becomes a problem.
- The project moves off Windows hosts.
