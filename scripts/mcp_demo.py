"""Demo client: list the MCP tools and search for "semaglutide MACE" on a running server.

Start the server first (``uv run lifesci-mcp``). Reads MCP_TOKEN (and optionally MCP_URL) from
the environment or .env. Prints no secrets.
"""

import asyncio
import os
import sys

import httpx2
from core.tools import SearchLiteratureOutput
from dotenv import load_dotenv
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

DEFAULT_URL = "http://127.0.0.1:8001/mcp"
QUERY = "semaglutide MACE"


async def demo(url: str, token: str) -> None:
    http = httpx2.AsyncClient(headers={"X-MCP-Token": token})
    async with http, Client(streamable_http_client(url, http_client=http)) as client:
        listed = await client.list_tools()
        print("tools:", ", ".join(tool.name for tool in listed.tools))
        result = await client.call_tool(
            "search_literature", {"query": QUERY, "top_k": 3}
        )
        if result.is_error:
            raise SystemExit(f"search_literature failed: {result.content}")
        out = SearchLiteratureOutput.model_validate(result.structured_content)
        print(f"top 3 for {QUERY!r} (est. cost ${out.usage.est_cost_usd:.8f}):")
        print(f"{'passage_id':>10}  {'pmcid':<12}  section")
        for passage in out.passages[:3]:
            print(
                f"{passage.passage_id:>10}  {passage.document_id:<12}  {passage.section}"
            )


def main() -> int:
    load_dotenv()
    token = os.environ.get("MCP_TOKEN")
    if not token:
        print("MCP_TOKEN is not set", file=sys.stderr)
        return 1
    asyncio.run(demo(os.environ.get("MCP_URL", DEFAULT_URL), token))
    return 0


if __name__ == "__main__":
    sys.exit(main())
