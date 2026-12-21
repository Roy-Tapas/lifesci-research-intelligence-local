# lifesci-mcp

MCP retrieval service ([ADR 0007](../../docs/adr/0007-mcp-server-vs-direct-tool-calls.md),
[ADR 0014](../../docs/adr/0014-mcp-readonly-role-and-transport.md)). Five tools from
`core.tools`: `search_literature`, `get_article_metadata`, `get_article_section`,
`get_related_articles`, `validate_citation`. Stateless streamable HTTP with JSON responses at
`/mcp`; requests need the `X-MCP-Token` header. It connects as the read-only role `lifesci_mcp`.

First-time setup, then run on port 8001:

```
uv run python -m retrieval.migrate
uv run python -m retrieval.provision   # sets the role password and MCP_TOKEN in .env
uv run lifesci-mcp
uv run python scripts/mcp_demo.py      # in another terminal
```

`search_literature` embeds the query with Vertex AI (a few tokens); reranking is off.
