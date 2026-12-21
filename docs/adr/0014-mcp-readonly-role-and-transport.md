# 0014: MCP service runs as a read-only database role over stateless JSON HTTP

## Status

Accepted

## Date

2026-12-20

## Context

[ADR 0007](0007-mcp-server-vs-direct-tool-calls.md) puts retrieval behind a remote MCP server. [ADR 0006](0006-knowledge-app-schemas-embedding-1536.md) says that service reads `knowledge` only and cannot touch `app`, and left the roles to be built. Step 5.1 builds the service and needs to settle four things: the database role, the transport, local authentication, and what "related" means for `get_related_articles`, which no document defines.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Separate login role `lifesci_mcp` with `SELECT` on `knowledge`** | The boundary is enforced by Postgres, whatever the application does; testable | One more role and a password to provision |
| Same owner role as the migrator | Nothing to set up | A bug or prompt-injected argument could write the corpus or read user data |
| Stateful MCP sessions with SSE | Server can push events | Needs sticky routing on Cloud Run; nothing here needs push |
| **Stateless streamable HTTP with JSON responses** | Each request stands alone; any instance can serve it; easy to test | No server-initiated messages (not needed) |

## Decision

1. **Role.** Migration `005_mcp_role.sql` creates `lifesci_mcp` (`LOGIN`, no superuser, no create rights, `default_transaction_read_only = on`), grants `USAGE` on `knowledge` and `public` (the vector and BM25 operators live there) and `SELECT` on every table in `knowledge`, with default privileges for later tables, and revokes everything on `app`. The file sets no password and can be run again, because tests run it in many throwaway databases. `python -m retrieval.provision` sets a generated password and writes `MCP_DATABASE_URL` and `MCP_TOKEN` to `.env` without printing them.
2. **Transport.** `stateless_http=True` and `json_response=True`. One short-lived database connection per tool call.
3. **Authentication.** A shared token in the `X-MCP-Token` header, checked in constant time before any MCP handling; a missing or wrong token gets 401. This is for local use. On Cloud Run, IAM replaces it (ADR 0007).
4. **Tools.** Parameters carry the limits of the `core.tools` models, and the models validate again inside the tool. `search_literature` is hybrid search with reranking off, and all four `SearchFilters` fields are applied in SQL. `get_article_section` pages with `start_after`. All SQL is in `retrieval.store` and `retrieval.search` (ADR 0008).
5. **"Related".** The articles whose passages are nearest, by cosine distance, to the mean passage embedding of the given article; an article ranks by its nearest passage among the 200 closest passages. This is a simple, cheap definition and is not tuned or evaluated.

## Consequences

### Positive

- A compromised or misled MCP process cannot change the corpus or read user data; a test proves it.
- Filters in the tool contract really filter.

### Negative

- A connection per call costs a few milliseconds locally; a pool can replace it later.
- The first `search_literature` call after start-up can take many seconds (Vertex AI client and credentials), and a client with a short read timeout can fail once.

### Risks

- **Future migration adds a table to `knowledge` with its own grants.** Default privileges give `SELECT` only; the role test would catch a write grant.
- **Related articles are poor.** Not evaluated; the tool is advisory and its results are checked like any other passage.

## Evidence (fill in later)

`packages/retrieval/tests/test_mcp_role.py` and `services/mcp/tests/test_mcp_service.py`. Related-article quality has not been measured.

## Revisit when

- The agent runtime is deployed and Cloud Run IAM can replace the token.
- Tool latency shows that a connection pool is needed.
- Evaluation shows that related articles matter to answer quality.
