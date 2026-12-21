"""Postgres adapters for the app schema (ADR 0008): one class, because the ports share tables.

Every method is atomic. Lease and quota decisions use the database clock (now()). The lease check
and the write that depends on it are one statement or one locked transaction.
"""

import hashlib
from collections.abc import Collection
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from core.contracts import (
    AgentContext,
    AgentMessage,
    CitablePassage,
    Claim,
    CreateSessionResponse,
    LoadedSession,
    ResearchResult,
    Run,
    RunEvent,
    RunStatus,
    SessionMessage,
    StageEvent,
    ToolEvent,
)
from core.errors import (
    IdempotencyConflictError,
    KillSwitchEngagedError,
    LeaseLostError,
    QuotaExceededError,
)
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

RUN_COLS = (
    "run_id, session_id, idempotency_key, mode, status, screened, attempts, tokens, "
    "est_cost_usd, created_at, started_at, finished_at"
)
HELD = "lease_token = %s AND lease_expires_at > now() AND status = 'running'"
TERMINAL = {
    RunStatus.SUCCEEDED,
    RunStatus.ABSTAINED,
    RunStatus.BLOCKED,
    RunStatus.FAILED,
}


def run_from(row: tuple[Any, ...]) -> Run:
    return Run(
        run_id=row[0],
        session_id=row[1],
        idempotency_key=row[2],
        mode=row[3],
        status=RunStatus(row[4]),
        screened=row[5],
        attempts=row[6],
        tokens=row[7],
        est_cost_usd=Decimal(row[8]),
        created_at=row[9],
        started_at=row[10],
        finished_at=row[11],
    )


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def passage_from(row: tuple[Any, ...]) -> CitablePassage:
    return CitablePassage(
        passage_id=row[0],
        document_id=row[1],
        section=row[2],
        source_url=row[3],
        text=row[4],
    )


RESERVE_USER_SQL = (
    "INSERT INTO app.usage (user_id, day, questions)"
    " VALUES (%s, (now() AT TIME ZONE 'utc')::date, 1)"
    " ON CONFLICT (user_id, day) DO UPDATE SET questions = app.usage.questions + 1"
    " WHERE app.usage.questions < %s RETURNING questions"
)
RESERVE_GLOBAL_SQL = (
    "INSERT INTO app.usage_global (day, questions)"
    " VALUES ((now() AT TIME ZONE 'utc')::date, 1)"
    " ON CONFLICT (day) DO UPDATE SET questions = app.usage_global.questions + 1"
    " WHERE app.usage_global.questions < %s RETURNING questions"
)
PASSAGE_SQL = (
    "SELECT p.passage_id, p.document_id, p.section, d.source_url, p.text "
    "FROM knowledge.passages p JOIN knowledge.documents d USING (document_id)"
)


class PgStore:
    """Implements UserRepository, SessionRepository, QuotaRepository, RunRepository,
    RunEventRepository and AuditLog (not EvidenceRepository: see PgEvidence)."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        user_daily_limit: int = 10,
        global_daily_limit: int = 100,
        lease_seconds: int = 90,
        max_attempts: int = 2,
    ) -> None:
        self.pool = pool
        self.user_daily_limit = user_daily_limit
        self.global_daily_limit = global_daily_limit
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts

    async def ready(self) -> bool:
        try:
            async with self.pool.connection() as conn:
                await conn.execute("SELECT 1")
        except Exception:  # noqa: BLE001  any failure means not ready
            return False
        return True

    # AuditLog, UserRepository

    async def record(
        self,
        event_type: Literal["authentication_failed", "ownership_denied"],
        user_id: str | None = None,
        session_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO app.audit (user_id, event_type, session_id, run_id)"
                " VALUES (%s, %s, %s, %s)",
                (user_id, event_type, session_id, run_id),
            )

    async def upsert(self, user_id: str, email: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO app.users (user_id, email) VALUES (%s, %s)"
                " ON CONFLICT (user_id) DO UPDATE SET email = EXCLUDED.email",
                (user_id, email),
            )

    # SessionRepository

    async def create(self, user_id: str) -> CreateSessionResponse:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO app.sessions (session_id, user_id) VALUES (%s, %s)"
                " RETURNING session_id, created_at",
                (uuid4(), user_id),
            )
            row = await cur.fetchone()
        assert row is not None
        return CreateSessionResponse(session_id=row[0], created_at=row[1])

    async def _summary(self, conn: AsyncConnection, session_id: UUID) -> str | None:
        cur = await conn.execute(
            "SELECT content FROM app.summaries WHERE session_id = %s"
            " ORDER BY summary_id DESC LIMIT 1",
            (session_id,),
        )
        row = await cur.fetchone()
        return None if row is None else str(row[0])

    async def load(self, session_id: UUID, user_id: str) -> LoadedSession | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT created_at FROM app.sessions WHERE session_id = %s AND user_id = %s",
                (session_id, user_id),
            )
            session = await cur.fetchone()
            if session is None:
                return None
            cur = await conn.execute(
                "SELECT role, content, created_at, result FROM app.messages"
                " WHERE session_id = %s ORDER BY message_id",
                (session_id,),
            )
            messages = [
                SessionMessage(
                    role=r[0],
                    content=r[1],
                    created_at=r[2],
                    result=None
                    if r[3] is None
                    else ResearchResult.model_validate(r[3]),
                )
                for r in await cur.fetchall()
            ]
            summary = await self._summary(conn, session_id)
        return LoadedSession(
            session_id=session_id,
            user_id=user_id,
            created_at=session[0],
            summary=summary,
            messages=messages,
        )

    async def load_agent_context(
        self, session_id: UUID, user_id: str
    ) -> AgentContext | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM app.sessions WHERE session_id = %s AND user_id = %s",
                (session_id, user_id),
            )
            if await cur.fetchone() is None:
                return None
            cur = await conn.execute(
                "SELECT m.role, m.content FROM app.messages m"
                " JOIN app.runs r ON r.run_id = m.run_id"
                " WHERE m.session_id = %s AND r.status IN ('succeeded', 'abstained')"
                " ORDER BY m.message_id",
                (session_id,),
            )
            messages = [
                AgentMessage(role=r[0], content=r[1]) for r in await cur.fetchall()
            ]
            summary = await self._summary(conn, session_id)
        return AgentContext(summary=summary, messages=messages)

    # QuotaRepository

    async def kill_switch_engaged(self) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT kill_switch FROM app.controls")
            row = await cur.fetchone()
        return bool(row and row[0])

    # RunRepository

    async def create_run(
        self,
        session_id: UUID,
        user_id: str,
        idempotency_key: str,
        mode: Literal["baseline", "agentic"],
        content: str,
    ) -> Run:
        digest = content_hash(content)
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"INSERT INTO app.runs (run_id, session_id, idempotency_key, mode, content_sha256)"
                f" VALUES (%s, %s, %s, %s, %s)"
                f" ON CONFLICT (session_id, idempotency_key) DO NOTHING RETURNING {RUN_COLS}",
                (uuid4(), session_id, idempotency_key, mode, digest),
            )
            row = await cur.fetchone()
            if row is None:
                cur = await conn.execute(
                    f"SELECT {RUN_COLS}, content_sha256 FROM app.runs"
                    f" WHERE session_id = %s AND idempotency_key = %s",
                    (session_id, idempotency_key),
                )
                existing = await cur.fetchone()
                assert existing is not None
                if (existing[3], existing[12]) != (mode, digest):
                    raise IdempotencyConflictError
                return run_from(existing)
            # A new run: reserve one question from the user's and the overall quota.
            for sql, params in (
                (RESERVE_USER_SQL, (user_id, self.user_daily_limit)),
                (RESERVE_GLOBAL_SQL, (self.global_daily_limit,)),
            ):
                cur = await conn.execute(sql, params)  # type: ignore[call-overload]
                if await cur.fetchone() is None:
                    raise QuotaExceededError  # rolls back the run and the other reservation
            await conn.execute(
                "INSERT INTO app.messages (session_id, run_id, role, content)"
                " VALUES (%s, %s, 'user', %s)",
                (session_id, row[0], content),
            )
            return run_from(row)

    async def record_screen(self, run_id: UUID, passed: bool) -> Run | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE app.runs SET screened = true,"
                f" status = CASE WHEN %s THEN status ELSE 'blocked' END,"
                f" finished_at = CASE WHEN %s THEN NULL ELSE now() END"
                f" WHERE run_id = %s AND status = 'queued' AND NOT screened"
                f" RETURNING {RUN_COLS}",
                (passed, passed, run_id),
            )
            row = await cur.fetchone()
        return run_from(row) if row else await self.get(run_id)

    async def claim(self, run_id: UUID) -> Claim | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT kill_switch FROM app.controls")
            switch = await cur.fetchone()
            if switch and switch[0]:
                raise KillSwitchEngagedError
            cur = await conn.execute(
                "SELECT status, screened, attempts,"
                " coalesce(lease_expires_at > now(), false) FROM app.runs"
                " WHERE run_id = %s FOR UPDATE",
                (run_id,),
            )
            state = await cur.fetchone()
            if state is None:
                return None
            status, screened, attempts, live = state
            if status == "running":
                if live:
                    return None
                if attempts >= self.max_attempts:
                    await conn.execute(
                        "UPDATE app.runs SET status = 'failed', lease_token = NULL,"
                        " lease_expires_at = NULL, finished_at = now() WHERE run_id = %s",
                        (run_id,),
                    )
                    return None
            elif not (status == "queued" and screened):
                return None
            token = uuid4()
            cur = await conn.execute(
                f"UPDATE app.runs SET status = 'running', attempts = attempts + 1,"
                f" lease_token = %s, lease_expires_at = now() + make_interval(secs => %s),"
                f" started_at = coalesce(started_at, now()) WHERE run_id = %s"
                f" RETURNING {RUN_COLS}",
                (token, self.lease_seconds, run_id),
            )
            row = await cur.fetchone()
            assert row is not None
            await conn.execute(
                "DELETE FROM app.evidence_refs WHERE run_id = %s", (run_id,)
            )
            cur = await conn.execute(
                "SELECT content FROM app.messages WHERE run_id = %s AND role = 'user'",
                (run_id,),
            )
            question = await cur.fetchone()
            assert question is not None
            return Claim(run=run_from(row), lease_token=token, question=question[0])

    async def renew(self, run_id: UUID, lease_token: UUID) -> None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE app.runs SET lease_expires_at = now() + make_interval(secs => %s)"
                f" WHERE run_id = %s AND {HELD}",
                (self.lease_seconds, run_id, lease_token),
            )
            if cur.rowcount != 1:
                raise LeaseLostError

    async def add_usage(
        self, run_id: UUID, lease_token: UUID, tokens: int, est_cost_usd: Decimal
    ) -> Run:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE app.runs SET tokens = tokens + %s, est_cost_usd = est_cost_usd + %s"
                f" WHERE run_id = %s AND {HELD} RETURNING {RUN_COLS}",
                (tokens, est_cost_usd, run_id, lease_token),
            )
            row = await cur.fetchone()
        if row is None:
            raise LeaseLostError
        return run_from(row)

    async def update_status(
        self, run_id: UUID, lease_token: UUID, result: ResearchResult
    ) -> Run:
        if result.run_id != run_id or result.status not in TERMINAL:
            raise ValueError("result must have a terminal status and this run_id")
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"UPDATE app.runs SET status = %s, finished_at = now(), lease_token = NULL,"
                f" lease_expires_at = NULL WHERE run_id = %s AND {HELD} RETURNING {RUN_COLS}",
                (result.status.value, run_id, lease_token),
            )
            row = await cur.fetchone()
            if row is None:
                raise LeaseLostError
            if result.status in (RunStatus.SUCCEEDED, RunStatus.ABSTAINED):
                await conn.execute(
                    "INSERT INTO app.messages (session_id, run_id, role, content, result)"
                    " VALUES (%s, %s, 'assistant', %s, %s)",
                    (
                        row[1],
                        run_id,
                        result.answer,
                        Jsonb(result.model_dump(mode="json")),
                    ),
                )
            return run_from(row)

    async def get(self, run_id: UUID) -> Run | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {RUN_COLS} FROM app.runs WHERE run_id = %s", (run_id,)
            )
            row = await cur.fetchone()
        return run_from(row) if row else None

    async def get_result(self, run_id: UUID) -> ResearchResult | None:
        run = await self.get(run_id)
        if run is None or run.status not in TERMINAL:
            return None
        if run.status in (RunStatus.SUCCEEDED, RunStatus.ABSTAINED):
            async with self.pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT result FROM app.messages WHERE run_id = %s AND role = 'assistant'",
                    (run_id,),
                )
                row = await cur.fetchone()
            if row is not None:
                return ResearchResult.model_validate(row[0])
        return ResearchResult(run_id=run_id, status=run.status)

    # RunEventRepository

    async def append(
        self, run_id: UUID, lease_token: UUID, event: StageEvent | ToolEvent
    ) -> RunEvent:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"SELECT 1 FROM app.runs WHERE run_id = %s AND {HELD} FOR UPDATE",
                (run_id, lease_token),
            )
            if await cur.fetchone() is None:
                raise LeaseLostError
            cur = await conn.execute(
                "SELECT coalesce(max(seq) + 1, 0) FROM app.run_events WHERE run_id = %s",
                (run_id,),
            )
            seq_row = await cur.fetchone()
            assert seq_row is not None
            seq = int(seq_row[0])
            if isinstance(event, StageEvent):
                public = RunEvent(
                    run_id=run_id, seq=seq, type="stage", stage=event.stage
                )
            else:
                public = RunEvent(
                    run_id=run_id,
                    seq=seq,
                    type="tool",
                    tool=event.tool,
                    latency_ms=event.latency_ms,
                )
            await conn.execute(
                "INSERT INTO app.run_events (run_id, seq, event) VALUES (%s, %s, %s)",
                (run_id, seq, Jsonb(public.model_dump(mode="json"))),
            )
        return public

    async def list_events(self, run_id: UUID) -> list[RunEvent]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT event FROM app.run_events WHERE run_id = %s ORDER BY seq",
                (run_id,),
            )
            return [RunEvent.model_validate(r[0]) for r in await cur.fetchall()]


class PgEvidence:
    """EvidenceRepository. A separate class, because AuditLog.record has the same name."""

    def __init__(self, store: PgStore) -> None:
        self.pool = store.pool
        self.store = store

    async def record(
        self, run_id: UUID, lease_token: UUID, passage_ids: Collection[int]
    ) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"SELECT 1 FROM app.runs WHERE run_id = %s AND {HELD} FOR SHARE",
                (run_id, lease_token),
            )
            if await cur.fetchone() is None:
                raise LeaseLostError
            await conn.cursor().executemany(
                "INSERT INTO app.evidence_refs (run_id, passage_id) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                [(run_id, pid) for pid in sorted(set(passage_ids))],
            )

    async def resolve(
        self, run_id: UUID, passage_ids: Collection[int]
    ) -> dict[int, CitablePassage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"{PASSAGE_SQL} JOIN app.evidence_refs e ON e.passage_id = p.passage_id"
                f" WHERE e.run_id = %s AND p.passage_id = ANY(%s)",
                (run_id, list(passage_ids)),
            )
            return {r[0]: passage_from(r) for r in await cur.fetchall()}

    async def get_cited_passage(
        self, run_id: UUID, passage_id: int
    ) -> CitablePassage | None:
        result = await self.store.get_result(run_id)
        if result is None or passage_id not in {c.passage_id for c in result.citations}:
            return None
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"{PASSAGE_SQL} WHERE p.passage_id = %s", (passage_id,)
            )
            row = await cur.fetchone()
        return passage_from(row) if row else None
