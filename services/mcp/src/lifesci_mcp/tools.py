"""The five retrieval tools. They validate against ``core.tools`` and call ``retrieval``.

No SQL here (ADR 0008). Search is hybrid with reranking off. Text that tools return is
untrusted data and is never interpreted by this service.
"""

import math
from collections.abc import Callable
from contextlib import AbstractContextManager
from decimal import Decimal
from typing import Any

import anyio.to_thread
import psycopg
from core import tools as contracts
from core.contracts import Contract
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from retrieval import search, store

Connect = Callable[[], AbstractContextManager[psycopg.Connection]]

# Estimate for gemini-embedding-001 text input; the query is the only paid call (no rerank).
EMBED_USD_PER_1K_TOKENS = Decimal("0.00015")
TOKENS_PER_WORD = 1.3


def embedding_cost(query: str) -> Decimal:
    """Estimated cost in USD of embedding ``query``."""
    tokens = math.ceil(len(query.split()) * TOKENS_PER_WORD)
    return Decimal(tokens) / 1000 * EMBED_USD_PER_1K_TOKENS


def _field(model: type[Any], name: str) -> Any:
    """The contract's own field (type limits, default) used as a tool parameter default."""
    return model.model_fields[name]


def _validate[M: Contract](model: type[M], **values: Any) -> M:
    try:
        return model.model_validate(values)
    except ValueError as exc:
        raise ToolError(f"invalid arguments: {exc}") from exc


def build_server(connect: Connect, embed: search.Embed | None = None) -> MCPServer:
    """An MCP server whose tools read through ``connect()``, one connection per call."""
    server = MCPServer("lifesci-retrieval")

    async def run[T](work: Callable[[psycopg.Connection], T]) -> T:
        def job() -> T:
            with connect() as conn:
                return work(conn)

        try:
            return await anyio.to_thread.run_sync(job)
        except store.StoreError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(structured_output=True)
    async def search_literature(
        query: str = _field(contracts.SearchLiteratureInput, "query"),
        filters: contracts.SearchFilters | None = None,
        top_k: int = _field(contracts.SearchLiteratureInput, "top_k"),
    ) -> contracts.SearchLiteratureOutput:
        """Hybrid (dense + BM25) search over the corpus. Reranking is off."""
        req = _validate(
            contracts.SearchLiteratureInput, query=query, filters=filters, top_k=top_k
        )

        def work(conn: psycopg.Connection) -> list[contracts.Passage]:
            return search.hybrid_search(
                conn,
                req.query,
                req.top_k,
                embed=embed,
                rerank=False,
                filters=req.filters,
            )

        passages = await run(work)
        usage = contracts.RetrievalUsage(est_cost_usd=embedding_cost(req.query))
        return contracts.SearchLiteratureOutput(passages=passages, usage=usage)

    @server.tool(structured_output=True)
    async def get_article_metadata(
        pmcid: str = _field(contracts.GetArticleMetadataInput, "pmcid"),
    ) -> contracts.ArticleMetadata:
        """Title, DOI, year, journal, version and license of one article."""
        req = _validate(contracts.GetArticleMetadataInput, pmcid=pmcid)
        found = await run(lambda conn: store.get_article_metadata(conn, req.pmcid))
        if found is None:
            raise ToolError(f"{req.pmcid} is not in the corpus")
        return found

    @server.tool(structured_output=True)
    async def get_article_section(
        pmcid: str = _field(contracts.GetArticleSectionInput, "pmcid"),
        section: str = _field(contracts.GetArticleSectionInput, "section"),
        max_chars: int = _field(contracts.GetArticleSectionInput, "max_chars"),
        start_after: int | None = _field(
            contracts.GetArticleSectionInput, "start_after"
        ),
    ) -> contracts.SectionText:
        """Whole passages of one section, at most max_chars in total. If truncated, call again
        with start_after set to the last passage_id returned."""
        req = _validate(
            contracts.GetArticleSectionInput,
            pmcid=pmcid,
            section=section,
            max_chars=max_chars,
            start_after=start_after,
        )
        found = await run(
            lambda conn: store.get_article_section(
                conn, req.pmcid, req.section, req.max_chars, req.start_after
            )
        )
        if found is None:
            raise ToolError(f"{req.pmcid} has no section {req.section!r}")
        return found

    @server.tool(structured_output=True)
    async def get_related_articles(
        pmcid: str = _field(contracts.GetRelatedArticlesInput, "pmcid"),
        limit: int = _field(contracts.GetRelatedArticlesInput, "limit"),
    ) -> contracts.GetRelatedArticlesOutput:
        """Up to 5 articles closest in content to the given one."""
        req = _validate(contracts.GetRelatedArticlesInput, pmcid=pmcid, limit=limit)
        found = await run(
            lambda conn: store.get_related_articles(conn, req.pmcid, req.limit)
        )
        if found is None:
            raise ToolError(f"{req.pmcid} is not in the corpus")
        return contracts.GetRelatedArticlesOutput(articles=found)

    @server.tool(structured_output=True)
    async def validate_citation(
        passage_id: int = _field(contracts.ValidateCitationInput, "passage_id"),
    ) -> contracts.CitationCheck:
        """Check that a passage exists and where it came from. Does not check that it supports
        any claim."""
        req = _validate(contracts.ValidateCitationInput, passage_id=passage_id)
        return await run(lambda conn: store.check_citation(conn, req.passage_id))

    return server
