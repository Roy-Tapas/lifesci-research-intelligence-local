"""Test scaffolding: a throwaway Postgres database per test, a scriptable fake agent service
reached through the real HTTP client code, and helpers for SSE. No paid calls."""

import asyncio
import json
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
import pytest
import pytest_asyncio
from api.adapters.agent_http import HttpAgentOrchestrator
from api.adapters.postgres import PgEvidence, PgStore
from api.adapters.screener import LocalStubScreener
from api.app import create_app
from api.deps import Deps
from api.settings import Settings
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretStr
from retrieval import migrate as m

if sys.platform == "win32":  # psycopg's async mode cannot use the Proactor loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

URL_1 = "https://europepmc.org/article/PMC/PMC1"
TEXT = {
    1: "Semaglutide produced a mean change of -15.2% in body weight at week 104.",
    2: "Placebo produced a mean change of -2.6% in body weight.",
    3: "Nausea was the most common adverse event.",
}


@pytest.fixture(scope="session")
def template_db() -> Iterator[tuple[str, str]]:
    """A migrated database with three passages, copied for each test. Yields (url, name)."""
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"api_tpl_{uuid.uuid4().hex[:10]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        with psycopg.connect(make_conninfo(url, dbname=name)) as conn:
            m.migrate(conn, m.load_migrations())
            conn.execute(
                "INSERT INTO knowledge.documents (document_id, version, title, license,"
                " source_url, raw_uri, checksum, pipeline_ver)"
                " VALUES ('PMC1', 'v1', 't', 'cc-by', %s, 'r', 'c', 'p')",
                (URL_1,),
            )
            for ordinal, text in TEXT.items():
                conn.execute(
                    "INSERT INTO knowledge.passages (passage_id, document_id, section, ordinal,"
                    " text, token_count, chunk_ver) VALUES (%s, 'PMC1', 'results', %s, %s, 5, 'c1')",
                    (ordinal, ordinal, text),
                )
            conn.commit()
        yield url, name
    finally:
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


@pytest.fixture
def db_url(template_db: tuple[str, str]) -> Iterator[str]:
    url, template = template_db
    name = f"api_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(name), sql.Identifier(template)
            )
        )
    try:
        yield make_conninfo(url, dbname=name)
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


@dataclass
class FakeAgent:
    """A scriptable agent service. events are NDJSON objects; delay is seconds before each."""

    events: list[dict[str, Any]] = field(default_factory=list)
    delay: float = 0.0
    status_code: int = 200
    calls: list[dict[str, Any]] = field(default_factory=list)

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.post("/runs")
        async def runs(body: dict[str, Any]) -> StreamingResponse:
            self.calls.append(body)

            async def stream() -> AsyncIterator[str]:
                for event in self.events:
                    if self.delay:
                        await asyncio.sleep(self.delay)
                    yield json.dumps(event) + "\n"

            return StreamingResponse(
                stream(),
                media_type="application/x-ndjson",
                status_code=self.status_code,
            )

        return app


def tool(name: str = "search_literature") -> dict[str, Any]:
    return {"type": "progress", "event": "tool", "name": name}


def retrieved(*ids: int) -> dict[str, Any]:
    return {"type": "retrieved", "passage_ids": list(ids)}


# A quote of passage 1 that is long enough for gate G6 (40 characters, 6 words).
QUOTE_1 = "produced a mean change of -15.2% in body weight at week 104"


def result(
    answer: str = "Semaglutide reduced weight [P1].",
    citations: list[tuple[int, str]] | None = None,
    cost: float = 0.05,
) -> dict[str, Any]:
    cites = [(1, QUOTE_1)] if citations is None else citations
    return {
        "type": "result",
        "final": False,
        "draft": {
            "answer": answer,
            "citations": [{"passage_id": p, "quote": q} for p, q in cites],
            "limitations": ["one trial"],
        },
        "cost_usd": cost,
        "turns": 3,
        "usage": {"input_tokens": 100, "output_tokens": 50},
    }


def good_run() -> list[dict[str, Any]]:
    return [tool(), retrieved(1, 2), tool("get_article_section"), result()]


@dataclass
class Env:
    app: FastAPI
    deps: Deps
    agent: FakeAgent
    pool: AsyncConnectionPool
    url: str
    store: PgStore

    def client(self, user: str | None = "alice") -> httpx.AsyncClient:
        headers = {} if user is None else {"X-Local-User-Sub": user}
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://api",
            headers=headers,
            timeout=30,
        )

    async def sql(
        self, query: str, params: tuple[Any, ...] = ()
    ) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(query, params)  # type: ignore[call-overload]
            return await cur.fetchall() if cur.description else []


@pytest_asyncio.fixture
async def env(db_url: str) -> AsyncIterator[Env]:
    pool = AsyncConnectionPool(db_url, open=False, min_size=1, max_size=12)
    await pool.open(wait=True)
    settings = Settings(
        database_url=SecretStr(db_url),
        local_identity=True,
        tail_poll_seconds=0.05,
        deadline_seconds=20,
    )
    store = PgStore(
        pool, lease_seconds=settings.lease_seconds, max_attempts=settings.max_attempts
    )
    agent = FakeAgent(events=good_run())
    agent_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent.app()), base_url="http://agent"
    )
    deps = Deps(
        settings=settings,
        users=store,
        sessions=store,
        quota=store,
        runs=store,
        run_events=store,
        evidence=PgEvidence(store),
        audit=store,
        screener=LocalStubScreener(),
        orchestrator=HttpAgentOrchestrator(agent_client),
        ready=store.ready,
    )
    try:
        yield Env(create_app(deps), deps, agent, pool, db_url, store)
    finally:
        await agent_client.aclose()
        await pool.close()


def parse_sse(text: str) -> list[dict[str, Any]]:
    """Parse an SSE body into [{"event", "id", "data": parsed JSON}]."""
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if ":" in line and not line.startswith(":"):
                key, _, value = line.partition(":")
                fields[key] = value.strip()
        if "data" in fields:
            out.append(
                {
                    "event": fields.get("event"),
                    "id": fields.get("id"),
                    "data": json.loads(fields["data"]),
                }
            )
    return out


async def new_session(client: httpx.AsyncClient) -> str:
    response = await client.post("/v1/sessions")
    assert response.status_code == 201
    return str(response.json()["session_id"])


async def post_message(
    client: httpx.AsyncClient,
    session_id: str,
    content: str = "What did semaglutide do?",
    key: str = "key-00001",
    mode: str = "agentic",
) -> httpx.Response:
    return await client.post(
        f"/v1/sessions/{session_id}/messages",
        json={"content": content, "mode": mode, "idempotency_key": key},
    )


async def ask(client: httpx.AsyncClient, **kwargs: Any) -> tuple[str, str]:
    """Create a session and a run. Returns (session_id, run_id)."""
    session_id = await new_session(client)
    response = await post_message(client, session_id, **kwargs)
    assert response.status_code == 202, response.text
    return session_id, str(response.json()["run_id"])


async def stream(
    client: httpx.AsyncClient, run_id: str, **headers: str
) -> list[dict[str, Any]]:
    response = await client.get(f"/v1/runs/{run_id}/events", headers=headers)
    assert response.status_code == 200, response.text
    return parse_sse(response.text)
