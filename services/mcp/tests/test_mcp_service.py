"""Tests for the MCP retrieval service: schemas, limits, paging, token check, and calls through
the real MCP client against the real ASGI app, in process. Database tests use a throwaway
database with the real migrations and skip if the local database is not reachable. No paid
calls are made: the embedder is fake."""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, asynccontextmanager
from decimal import Decimal
from typing import Any

import httpx2
import psycopg
import pytest
from core import tools as contracts
from lifesci_mcp import app as service
from lifesci_mcp import settings as cfg
from lifesci_mcp import tools as mcp_tools
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr
from retrieval import migrate as m

TOKEN = "t" * 32
DIM = 1536
EXPECTED_TOOLS = {
    "search_literature",
    "get_article_metadata",
    "get_article_section",
    "get_related_articles",
    "validate_citation",
}


def no_db() -> AbstractContextManager[psycopg.Connection]:
    raise AssertionError("the database must not be reached")


def fake_embed(_text: str) -> list[float]:
    return [1.0] + [0.0] * (DIM - 1)


@asynccontextmanager
async def mcp_client(
    connect: Callable[[], AbstractContextManager[psycopg.Connection]],
    token: str = TOKEN,
    sent_token: str | None = TOKEN,
):
    """The real MCP client talking to the real app through an in-process ASGI transport."""
    app = service.create_app(token, connect, fake_embed)
    headers = {} if sent_token is None else {cfg.TOKEN_HEADER: sent_token}
    async with app.router.lifespan_context(app):
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://127.0.0.1:8001",
            headers=headers,
        )
        async with (
            http,
            Client(
                streamable_http_client("http://127.0.0.1:8001/mcp", http_client=http)
            ) as c,
        ):
            yield c


def run[T](coro: Awaitable[T]) -> T:
    async def wrapper() -> T:
        return await coro

    return asyncio.run(wrapper())


def structured(result: Any) -> dict[str, Any]:
    assert not result.is_error, result.content
    return dict(result.structured_content)


# ---- no database needed ----


def test_healthz_needs_no_token_and_touches_no_database() -> None:
    async def go() -> list[int]:
        app = service.create_app(TOKEN, no_db, fake_embed)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://mcp"
        ) as http:
            ok = await http.get("/healthz")
            assert ok.json() == {"status": "ok"}
            return [
                ok.status_code,
                (await http.post("/healthz")).status_code,  # only GET is open
                (await http.get("/mcp")).status_code,  # everything else needs the token
                (await http.get("/healthz/x")).status_code,
            ]

    assert run(go()) == [200, 401, 401, 401]


def test_allowed_hosts_setting_is_parsed() -> None:
    assert cfg.parse_hosts("mcp:8001, other:9 ,,") == ["mcp:8001", "other:9"]
    assert cfg.parse_hosts("") == []


def test_transport_security_keeps_protection_on_with_extra_hosts() -> None:
    plain = service.transport_security()
    assert plain.enable_dns_rebinding_protection
    assert plain.allowed_hosts == service.LOCAL_HOSTS
    assert service.transport_security(["mcp:8001"]).allowed_hosts[-1] == "mcp:8001"


def test_mcp_accepts_only_listed_host_headers() -> None:
    """The compose bug: the agent calls Host mcp:8001, which was refused with 421."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {},
    }
    headers = {
        cfg.TOKEN_HEADER: TOKEN,
        "Accept": "application/json, text/event-stream",
    }

    async def status(allowed: list[str], host: str, token: bool = True) -> int:
        app = service.create_app(TOKEN, no_db, fake_embed, allowed_hosts=allowed)
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://x"
        ) as http:
            sent = {**headers, "Host": host}
            if not token:
                sent.pop(cfg.TOKEN_HEADER)
            return (await http.post("/mcp", json=body, headers=sent)).status_code

    assert run(status([], "mcp:8001")) == 421  # not listed
    assert run(status(["mcp:8001"], "mcp:8001")) == 200  # listed
    assert run(status(["mcp:8001"], "localhost:8001")) == 200  # local hosts still work
    assert (
        run(status(["mcp:8001"], "evil.example:8001")) == 421
    )  # protection is still on
    assert (
        run(status(["mcp:8001"], "mcp:8001", token=False)) == 401
    )  # the token still counts


def test_token_matches() -> None:
    assert service.token_matches("abc", "abc")
    assert not service.token_matches("abd", "abc")
    assert not service.token_matches(None, "abc")
    assert not service.token_matches("", "")


def test_embedding_cost_is_small_and_grows_with_length() -> None:
    assert mcp_tools.embedding_cost("a b") < mcp_tools.embedding_cost("a b c d e f g h")
    assert mcp_tools.embedding_cost("semaglutide MACE") < Decimal("0.0001")


def test_settings_require_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg, "load_dotenv", lambda: None)
    monkeypatch.delenv("MCP_DATABASE_URL", raising=False)
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="MCP_DATABASE_URL, MCP_TOKEN"):
        cfg.load_settings()
    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("MCP_TOKEN", "k" * 20)
    loaded = cfg.load_settings()
    assert loaded.port == 8001 and loaded.host == "127.0.0.1"
    assert "k" * 20 not in repr(loaded)


def test_settings_reject_short_token() -> None:
    with pytest.raises(ValueError):
        cfg.Settings(database_url=SecretStr("x"), token=SecretStr("short"))


def test_connector_builds_a_factory_without_connecting() -> None:
    settings = cfg.Settings(
        database_url=SecretStr("postgresql://x"), token=SecretStr("k" * 20)
    )
    assert callable(service.connector(settings))


def test_lists_exactly_the_five_tools_with_contract_limits() -> None:
    async def go() -> dict[str, Any]:
        async with mcp_client(no_db) as client:
            return {t.name: t.input_schema for t in (await client.list_tools()).tools}

    schemas = run(go())
    assert set(schemas) == EXPECTED_TOOLS
    props = schemas["search_literature"]["properties"]
    assert props["top_k"]["maximum"] == 20 and props["top_k"]["default"] == 8
    assert props["query"]["minLength"] == 3 and props["query"]["maxLength"] == 500
    filter_fields = schemas["search_literature"]["$defs"]["SearchFilters"]["properties"]
    assert set(filter_fields) == {"year_from", "year_to", "study_types", "sections"}
    section = schemas["get_article_section"]["properties"]
    assert (section["max_chars"]["minimum"], section["max_chars"]["maximum"]) == (
        4000,
        8000,
    )
    assert section["max_chars"]["default"] == 8000 and "start_after" in section
    assert schemas["get_related_articles"]["properties"]["limit"]["maximum"] == 5
    assert (
        schemas["validate_citation"]["properties"]["passage_id"]["exclusiveMinimum"]
        == 0
    )
    for name in ("get_article_metadata", "get_article_section", "get_related_articles"):
        assert (
            schemas[name]["properties"]["pmcid"]["pattern"] == contracts.PMCID_PATTERN
        )


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("search_literature", {"query": "semaglutide", "top_k": 21}),
        ("search_literature", {"query": "ab"}),
        (
            "search_literature",
            {"query": "semaglutide", "filters": {"year_from": 2024, "year_to": 2020}},
        ),
        ("get_related_articles", {"pmcid": "PMC1", "limit": 6}),
        (
            "get_article_section",
            {"pmcid": "PMC1", "section": "results", "max_chars": 9000},
        ),
        (
            "get_article_section",
            {"pmcid": "PMC1", "section": "results", "max_chars": 100},
        ),
        ("get_article_metadata", {"pmcid": "not-a-pmcid"}),
        ("validate_citation", {"passage_id": 0}),
    ],
)
def test_out_of_range_arguments_are_errors_and_never_reach_the_database(
    tool: str, args: dict[str, Any]
) -> None:
    async def go() -> Any:
        async with mcp_client(no_db) as client:
            return await client.call_tool(tool, args)

    assert run(go()).is_error is True


def test_unknown_argument_is_rejected() -> None:
    async def go() -> Any:
        async with mcp_client(no_db) as client:
            return await client.call_tool(
                "validate_citation", {"passage_id": 1, "extra": 1}
            )

    assert run(go()).is_error is True


# ---- token ----


def post(headers: dict[str, str]) -> int:
    async def go() -> int:
        app = service.create_app(
            TOKEN, no_db, fake_embed
        )  # one session manager per run
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8001"
            ) as http:
                body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                response = await http.post(
                    "/mcp",
                    json=body,
                    headers={
                        "content-type": "application/json",
                        "accept": "application/json, text/event-stream",
                        **headers,
                    },
                )
                return response.status_code

    return run(go())


def test_requests_without_or_with_wrong_token_get_401() -> None:
    assert post({}) == 401
    assert post({cfg.TOKEN_HEADER: "wrong"}) == 401
    assert post({cfg.TOKEN_HEADER: ""}) == 401
    assert post({"Authorization": f"Bearer {TOKEN}"}) == 401
    assert post({cfg.TOKEN_HEADER: TOKEN}) != 401


def test_the_real_client_cannot_connect_without_the_token() -> None:
    async def go() -> None:
        async with mcp_client(no_db, sent_token=None) as client:
            await client.list_tools()

    with pytest.raises(BaseException):  # noqa: B017 - the client's error type is the SDK's business
        run(go())


# ---- through the real client, against a database ----


@pytest.fixture
def db() -> Iterator[Callable[[], AbstractContextManager[psycopg.Connection]]]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"mcp_test_{uuid.uuid4().hex[:12]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    target = make_conninfo(url, dbname=name)
    with psycopg.connect(target) as setup:
        m.migrate(setup, m.load_migrations())
        for pmcid, year, study in (
            ("PMC1", 2015, "rct"),
            ("PMC2", 2023, "meta-analysis"),
        ):
            setup.execute(
                "INSERT INTO knowledge.documents (document_id, version, title, pub_year,"
                " study_type, license, source_url, raw_uri, checksum, pipeline_ver)"
                " VALUES (%s, 'v1', %s, %s, %s, 'cc-by', 'u', 'r', 'c', 'p')",
                (pmcid, f"Title {pmcid}", year, study),
            )
        vector = "[" + ",".join(["1"] + ["0"] * (DIM - 1)) + "]"
        rows = [
            ("PMC1", "results", 0, "semaglutide lowered cardiovascular events"),
            ("PMC2", "results", 0, "semaglutide reduced weight"),
        ] + [("PMC2", "discussion", i, f"{i} " + "d" * 2999) for i in range(5)]
        for pmcid, section, ordinal, text in rows:
            setup.execute(
                "INSERT INTO knowledge.passages (document_id, section, ordinal, text,"
                " token_count, embedding, embed_model, chunk_ver)"
                " VALUES (%s, %s, %s, %s, 5, %s::vector, 'fake', 'c1')",
                (pmcid, section, ordinal, text, vector),
            )
    try:
        yield lambda: psycopg.connect(target)
    finally:
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


def call(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
    tool: str,
    args: dict[str, Any],
) -> Any:
    async def go() -> Any:
        async with mcp_client(db) as client:
            return await client.call_tool(tool, args)

    return run(go())


def test_search_returns_contract_output_with_year_filters_applied(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
) -> None:
    everything = structured(
        call(db, "search_literature", {"query": "semaglutide", "top_k": 3})
    )
    out = contracts.SearchLiteratureOutput.model_validate(everything)
    assert {p.document_id for p in out.passages} == {"PMC1", "PMC2"}
    assert out.usage.est_cost_usd > 0

    old = structured(
        call(
            db,
            "search_literature",
            {"query": "semaglutide", "filters": {"year_to": 2016}},
        )
    )
    assert {p["document_id"] for p in old["passages"]} == {"PMC1"}
    new = structured(
        call(
            db,
            "search_literature",
            {"query": "semaglutide", "filters": {"year_from": 2020}},
        )
    )
    assert {p["document_id"] for p in new["passages"]} == {"PMC2"}
    typed = structured(
        call(
            db,
            "search_literature",
            {"query": "semaglutide", "filters": {"study_types": ["rct"]}},
        )
    )
    assert {p["document_id"] for p in typed["passages"]} == {"PMC1"}


def test_search_top_k_limits_the_result(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
) -> None:
    out = structured(
        call(db, "search_literature", {"query": "semaglutide", "top_k": 1})
    )
    assert len(out["passages"]) == 1


def test_metadata_and_citation(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
) -> None:
    meta = structured(call(db, "get_article_metadata", {"pmcid": "PMC1"}))
    assert meta["title"] == "Title PMC1" and meta["year"] == 2015
    missing = call(db, "get_article_metadata", {"pmcid": "PMC999"})
    assert missing.is_error is True

    found = structured(
        call(db, "search_literature", {"query": "semaglutide", "top_k": 1})
    )
    pid = found["passages"][0]["passage_id"]
    check = structured(call(db, "validate_citation", {"passage_id": pid}))
    assert check["exists"] is True and check["license"] == "cc-by"
    gone = structured(call(db, "validate_citation", {"passage_id": 10**9}))
    assert gone == {
        "exists": False,
        "document_id": None,
        "section": None,
        "license": None,
    }


def test_related_articles(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
) -> None:
    out = structured(call(db, "get_related_articles", {"pmcid": "PMC1", "limit": 5}))
    assert [a["pmcid"] for a in out["articles"]] == ["PMC2"]
    assert call(db, "get_related_articles", {"pmcid": "PMC999"}).is_error is True


def test_section_paging_through_the_client(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
) -> None:
    async def go() -> list[list[int]]:
        pages: list[list[int]] = []
        cursor: int | None = None
        async with mcp_client(db) as client:
            for _ in range(10):
                args: dict[str, Any] = {
                    "pmcid": "PMC2",
                    "section": "discussion",
                    "max_chars": 8000,
                }
                if cursor is not None:
                    args["start_after"] = cursor
                page = structured(await client.call_tool("get_article_section", args))
                assert sum(len(p["text"]) for p in page["passages"]) <= 8000
                pages.append([p["passage_id"] for p in page["passages"]])
                if not page["truncated"]:
                    break
                cursor = page["passages"][-1]["passage_id"]
        return pages

    pages = run(go())
    flat = [pid for page in pages for pid in page]
    assert len(pages) == 3 and len(flat) == 5 and flat == sorted(set(flat))


def test_section_errors(
    db: Callable[[], AbstractContextManager[psycopg.Connection]],
) -> None:
    bad = call(
        db,
        "get_article_section",
        {"pmcid": "PMC2", "section": "discussion", "start_after": 10**9},
    )
    assert bad.is_error is True
    none = call(db, "get_article_section", {"pmcid": "PMC2", "section": "nope"})
    assert none.is_error is True
    assert "SELECT" not in json.dumps([c.model_dump() for c in none.content])


def test_database_failure_does_not_leak_connection_details() -> None:
    def broken() -> AbstractContextManager[psycopg.Connection]:
        raise psycopg.OperationalError("password=hunter2 host=secret")

    result = call(broken, "validate_citation", {"passage_id": 1})
    assert result.is_error is True
    assert "hunter2" not in json.dumps([c.model_dump() for c in result.content])
