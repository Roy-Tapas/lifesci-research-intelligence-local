"""The FastAPI app: routes for docs/api.md. Gates run in the order of docs/architecture/sequences.md.

G1 is a dependency, so it runs before parameter or body validation. Message bodies are parsed by
hand for the same reason: 401, 404 and 429 (kill switch) must come before 422.
"""

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import httpx
import uvicorn
from core.contracts import (
    CitablePassage,
    CreateSessionResponse,
    MessageAccepted,
    SessionResponse,
)
from core.errors import KillSwitchEngagedError
from fastapi import Depends, FastAPI, Header, Request, Response
from psycopg_pool import AsyncConnectionPool
from sse_starlette.sse import EventSourceResponse

from api import errors, service
from api.adapters.agent_http import HttpAgentOrchestrator
from api.adapters.postgres import PgEvidence, PgStore
from api.adapters.screener import LocalStubScreener
from api.deps import Deps
from api.events import parse_last_event_id, sse_stream
from api.identity import AuthenticatedUser, get_user
from api.settings import load_settings

User = Annotated[AuthenticatedUser, Depends(get_user)]


def get_deps(request: Request) -> Deps:
    deps: Deps = request.app.state.deps
    return deps


def create_app(deps: Deps, pool: AsyncConnectionPool | None = None) -> FastAPI:
    """Build the app. If pool is given, the app opens and closes it."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if pool is not None:
            await pool.open(wait=True)
        try:
            yield
        finally:
            if pool is not None:
                await pool.close()

    app = FastAPI(title="LifeSci Research Intelligence API", lifespan=lifespan)
    app.state.deps = deps
    errors.install(app)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(response: Response) -> dict[str, str]:
        if await deps.ready():
            return {"status": "ready"}
        response.status_code = 503
        return {"status": "not ready"}

    @app.post("/v1/sessions", status_code=201)
    async def create_session(user: User) -> CreateSessionResponse:
        return await deps.sessions.create(user.user_id)

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: UUID, user: User) -> SessionResponse:
        loaded = await deps.sessions.load(session_id, user.user_id)
        if loaded is None:
            await deps.audit.record(
                "ownership_denied", user.user_id, session_id=session_id
            )
            raise errors.not_found()
        return SessionResponse(
            session_id=loaded.session_id,
            created_at=loaded.created_at,
            messages=loaded.messages,
        )

    @app.post("/v1/sessions/{session_id}/messages", status_code=202)
    async def post_message(
        session_id: UUID, request: Request, user: User
    ) -> MessageAccepted:
        return await service.submit_message(
            deps, user.user_id, session_id, await request.body()
        )

    @app.get("/v1/runs/{run_id}/events")
    async def run_events(
        run_id: UUID,
        user: User,
        last_event_id: Annotated[str | None, Header()] = None,
    ) -> EventSourceResponse:
        await service.require_run(deps, user.user_id, run_id)  # G2
        await service.require_kill_switch_off(deps)  # G3
        try:
            claim = await deps.runs.claim(run_id)  # G3 again; None means do not execute
        except KillSwitchEngagedError:
            raise errors.kill_switch() from None
        events = service.stream_run(
            deps, run_id, user.user_id, claim, parse_last_event_id(last_event_id)
        )
        return EventSourceResponse(sse_stream(events))

    @app.get("/v1/runs/{run_id}/passages/{passage_id}")
    async def get_passage(run_id: UUID, passage_id: int, user: User) -> CitablePassage:
        await service.require_run(deps, user.user_id, run_id)
        passage = await deps.evidence.get_cited_passage(run_id, passage_id)
        if passage is None:
            raise errors.not_found()
        return passage

    return app


def build_app() -> FastAPI:
    """Production wiring from the environment."""
    settings = load_settings()
    pool = AsyncConnectionPool(
        settings.database_url.get_secret_value(), open=False, min_size=1, max_size=10
    )
    store = PgStore(
        pool,
        user_daily_limit=settings.user_daily_limit,
        global_daily_limit=settings.global_daily_limit,
        lease_seconds=settings.lease_seconds,
        max_attempts=settings.max_attempts,
    )
    client = httpx.AsyncClient(
        base_url=settings.agent_url, timeout=httpx.Timeout(None, connect=5)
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
        orchestrator=HttpAgentOrchestrator(client),
        ready=store.ready,
    )
    return create_app(deps, pool)


def main() -> None:
    if (
        sys.platform == "win32"
    ):  # psycopg's async mode cannot use the default Proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    app = build_app()
    settings = app.state.deps.settings
    # loop="none": uvicorn's own loop factory would ignore the policy and use Proactor on Windows.
    uvicorn.run(app, host=settings.host, port=settings.port, loop="none")
