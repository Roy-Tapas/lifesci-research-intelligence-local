from collections.abc import AsyncIterator, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from core.contracts import (
    AgentContext,
    AgentEvent,
    AgentMessage,
    CitablePassage,
    Citation,
    Claim,
    CreateSessionResponse,
    DraftResult,
    LoadedSession,
    ResearchResult,
    RetrievedEvent,
    Run,
    RunEvent,
    RunLimits,
    RunStatus,
    SessionMessage,
    Stage,
    StageEvent,
    ToolEvent,
    ToolName,
)
from core.errors import (
    IdempotencyConflictError,
    KillSwitchEngagedError,
    LeaseLostError,
    QuotaExceededError,
    ScreeningUnavailableError,
)
from core.ports import (
    AgentOrchestrator,
    AuditLog,
    EvidenceRepository,
    KnowledgeRetriever,
    QuotaRepository,
    RunEventRepository,
    RunRepository,
    Screener,
    SessionRepository,
    UserRepository,
)
from core.tools import RetrievalUsage, SearchLiteratureInput, SearchLiteratureOutput
from mypy import api as mypy_api
from pydantic import HttpUrl, ValidationError

NOW = datetime(2026, 1, 1, tzinfo=UTC)
LEASE = timedelta(seconds=60)
LIMITS = RunLimits(max_cost_usd=Decimal(1), max_tokens=1000, max_turns=5, timeout_seconds=60)


def result_for(run_id: UUID, status: RunStatus, answer: str = "answer") -> ResearchResult:
    if status is RunStatus.SUCCEEDED:
        citation = Citation(
            document_id="PMC123456",
            passage_id=7,
            source_url=HttpUrl("https://europepmc.org/article/PMC/PMC123456"),
            section="results",
            quote="text",
        )
        return ResearchResult(run_id=run_id, status=status, answer=answer, citations=[citation])
    if status is RunStatus.ABSTAINED:
        return ResearchResult(run_id=run_id, status=status, answer=answer)
    return ResearchResult(run_id=run_id, status=status)


class FakeRetriever:
    async def search(self, req: SearchLiteratureInput) -> SearchLiteratureOutput:
        return SearchLiteratureOutput(passages=[], usage=RetrievalUsage(est_cost_usd=Decimal(0)))


class FakeScreener:
    def __init__(self, available: bool = True) -> None:
        self.available = available

    async def screen_prompt(self, text: str) -> bool:
        return self._screen(text)

    async def screen_response(self, text: str) -> bool:
        return self._screen(text)

    def _screen(self, text: str) -> bool:
        if not self.available:
            raise ScreeningUnavailableError
        return "flag me" not in text


class FakeAuditLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, str | None, UUID | None, UUID | None]] = []

    async def record(
        self,
        event_type: Literal["authentication_failed", "ownership_denied"],
        user_id: str | None = None,
        session_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> None:
        self.events.append((event_type, user_id, session_id, run_id))


class FakeUsers:
    def __init__(self) -> None:
        self.users: dict[str, tuple[str, str]] = {}

    async def upsert(self, user_id: str, email: str) -> None:
        _, role = self.users.get(user_id, ("", "reader"))
        self.users[user_id] = (email, role)


@dataclass
class StoredRun:
    run: Run
    user_message: SessionMessage
    content_hash: str
    assistant_message: SessionMessage | None = None
    lease_token: UUID | None = None
    lease_expires_at: datetime | None = None
    evidence: set[int] | None = None
    events: list[RunEvent] | None = None


class FakeStore:
    """In-memory session, quota, run, run event and evidence repositories.

    One class, because they share state as the Postgres tables do.
    """

    def __init__(self, user_limit: int = 10, global_limit: int = 100) -> None:
        self.now = NOW
        self.kill_switch = False
        self.user_limit = user_limit
        self.global_limit = global_limit
        self.max_attempts = 2
        self._sessions: dict[UUID, LoadedSession] = {}
        self._runs: dict[UUID, StoredRun] = {}
        self._usage: dict[tuple[str, date], int] = {}
        self.indexed: dict[int, CitablePassage] = {}

    async def create(self, user_id: str) -> CreateSessionResponse:
        session_id = self.add_session(user_id)
        return CreateSessionResponse(session_id=session_id, created_at=self.now)

    def add_session(self, user_id: str = "alice") -> UUID:
        session = LoadedSession(session_id=uuid4(), user_id=user_id, created_at=self.now)
        self._sessions[session.session_id] = session
        return session.session_id

    def _update(self, stored: StoredRun, **changes: Any) -> Run:
        stored.run = Run.model_validate(stored.run.model_dump() | changes)
        return stored.run.model_copy()

    def _messages(self, session_id: UUID, statuses: set[RunStatus]) -> list[SessionMessage]:
        messages: list[SessionMessage] = []
        for stored in self._runs.values():
            if stored.run.session_id == session_id and stored.run.status in statuses:
                messages.append(stored.user_message)
                if stored.assistant_message:
                    messages.append(stored.assistant_message)
        return messages

    async def load(self, session_id: UUID, user_id: str) -> LoadedSession | None:
        session = self._sessions.get(session_id)
        if session is None or session.user_id != user_id:
            return None
        return session.model_copy(update={"messages": self._messages(session_id, set(RunStatus))})

    async def load_agent_context(self, session_id: UUID, user_id: str) -> AgentContext | None:
        session = self._sessions.get(session_id)
        if session is None or session.user_id != user_id:
            return None
        eligible = {RunStatus.SUCCEEDED, RunStatus.ABSTAINED}
        messages = [
            AgentMessage(role=m.role, content=m.content)
            for m in self._messages(session_id, eligible)
        ]
        return AgentContext(summary=session.summary, messages=messages)

    async def kill_switch_engaged(self) -> bool:
        return self.kill_switch

    async def create_run(
        self,
        session_id: UUID,
        user_id: str,
        idempotency_key: str,
        mode: Literal["baseline", "agentic"],
        content: str,
    ) -> Run:
        content_hash = sha256(content.encode()).hexdigest()
        for stored in self._runs.values():
            run = stored.run
            if (run.session_id, run.idempotency_key) == (session_id, idempotency_key):
                if (run.mode, stored.content_hash) != (mode, content_hash):
                    raise IdempotencyConflictError
                return run.model_copy()
        today = self.now.date()
        used_by_user = self._usage.get((user_id, today), 0)
        used_by_all = sum(n for (_, day), n in self._usage.items() if day == today)
        if used_by_user >= self.user_limit or used_by_all >= self.global_limit:
            raise QuotaExceededError
        run = Run(
            run_id=uuid4(),
            session_id=session_id,
            idempotency_key=idempotency_key,
            mode=mode,
            created_at=self.now,
        )
        message = SessionMessage(role="user", content=content, created_at=self.now)
        self._runs[run.run_id] = StoredRun(run, message, content_hash)
        self._usage[user_id, today] = used_by_user + 1
        return run.model_copy()

    async def record_screen(self, run_id: UUID, passed: bool) -> Run | None:
        stored = self._runs.get(run_id)
        if stored is None:
            return None
        if stored.run.status is not RunStatus.QUEUED or stored.run.screened:
            return stored.run.model_copy()
        status = RunStatus.QUEUED if passed else RunStatus.BLOCKED
        return self._update(stored, screened=True, status=status)

    async def claim(self, run_id: UUID) -> Claim | None:
        if self.kill_switch:
            raise KillSwitchEngagedError
        stored = self._runs.get(run_id)
        if stored is None:
            return None
        run = stored.run
        if run.status is RunStatus.RUNNING:
            assert stored.lease_expires_at is not None
            if stored.lease_expires_at > self.now:
                return None
            if run.attempts >= self.max_attempts:
                stored.lease_token = stored.lease_expires_at = None
                self._update(stored, status=RunStatus.FAILED, finished_at=self.now)
                return None
        elif run.status is not RunStatus.QUEUED or not run.screened:
            return None
        stored.lease_token = uuid4()
        stored.lease_expires_at = self.now + LEASE
        stored.evidence = set()
        claimed = self._update(
            stored, status=RunStatus.RUNNING, attempts=run.attempts + 1, started_at=self.now
        )
        return Claim(run=claimed, lease_token=stored.lease_token, question=stored.user_message.content)

    def _held(self, run_id: UUID, lease_token: UUID) -> StoredRun:
        stored = self._runs.get(run_id)
        if (
            stored is None
            or stored.lease_token != lease_token
            or stored.lease_expires_at is None
            or stored.lease_expires_at <= self.now
        ):
            raise LeaseLostError
        return stored

    async def record(
        self, run_id: UUID, lease_token: UUID, passage_ids: Collection[int]
    ) -> None:
        stored = self._held(run_id, lease_token)
        stored.evidence = (stored.evidence or set()) | set(passage_ids)

    async def resolve(
        self, run_id: UUID, passage_ids: Collection[int]
    ) -> dict[int, CitablePassage]:
        stored = self._runs.get(run_id)
        recorded = (stored.evidence or set()) if stored else set()
        return {i: self.indexed[i] for i in passage_ids if i in recorded and i in self.indexed}

    async def renew(self, run_id: UUID, lease_token: UUID) -> None:
        self._held(run_id, lease_token).lease_expires_at = self.now + LEASE

    async def add_usage(
        self, run_id: UUID, lease_token: UUID, tokens: int, est_cost_usd: Decimal
    ) -> Run:
        stored = self._held(run_id, lease_token)
        return self._update(
            stored,
            tokens=stored.run.tokens + tokens,
            est_cost_usd=stored.run.est_cost_usd + est_cost_usd,
        )

    async def append(
        self, run_id: UUID, lease_token: UUID, event: StageEvent | ToolEvent
    ) -> RunEvent:
        stored = self._held(run_id, lease_token)
        stored.events = stored.events or []
        seq = len(stored.events)
        if isinstance(event, StageEvent):
            public = RunEvent(run_id=run_id, seq=seq, type="stage", stage=event.stage)
        else:
            public = RunEvent(
                run_id=run_id, seq=seq, type="tool", tool=event.tool, latency_ms=event.latency_ms
            )
        stored.events.append(public)
        return public

    async def list_events(self, run_id: UUID) -> list[RunEvent]:
        stored = self._runs.get(run_id)
        return list(stored.events or []) if stored else []

    async def get_result(self, run_id: UUID) -> ResearchResult | None:
        stored = self._runs.get(run_id)
        if stored is None or stored.run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
            return None
        if stored.assistant_message is not None:
            return stored.assistant_message.result
        return ResearchResult(run_id=run_id, status=stored.run.status)

    async def get_cited_passage(self, run_id: UUID, passage_id: int) -> CitablePassage | None:
        result = await self.get_result(run_id)
        if result is None or passage_id not in {c.passage_id for c in result.citations}:
            return None
        return self.indexed.get(passage_id)

    async def update_status(self, run_id: UUID, lease_token: UUID, result: ResearchResult) -> Run:
        if result.run_id != run_id or result.status in (RunStatus.QUEUED, RunStatus.RUNNING):
            raise ValueError("result must have a terminal status and this run_id")
        stored = self._held(run_id, lease_token)
        finished = self._update(stored, status=result.status, finished_at=self.now)
        if result.answer:
            stored.assistant_message = SessionMessage(
                role="assistant", content=result.answer, created_at=self.now, result=result
            )
        stored.lease_token = stored.lease_expires_at = None
        return finished

    async def get(self, run_id: UUID) -> Run | None:
        stored = self._runs.get(run_id)
        return None if stored is None else stored.run.model_copy()


class FakeOrchestrator:
    async def run(
        self,
        run_id: UUID,
        mode: Literal["baseline", "agentic"],
        question: str,
        context: AgentContext,
        limits: RunLimits,
    ) -> AsyncIterator[AgentEvent]:
        yield RetrievedEvent(passage_ids=[7])
        yield DraftResult(answer=f"{mode} answer")


# mypy checks each fake against its port at these assignments.
retriever: KnowledgeRetriever = FakeRetriever()
session_repository: SessionRepository = FakeStore()
quota_repository: QuotaRepository = FakeStore()
run_repository: RunRepository = FakeStore()
evidence_repository: EvidenceRepository = FakeStore()
run_event_repository: RunEventRepository = FakeStore()
screener: Screener = FakeScreener()
audit_log: AuditLog = FakeAuditLog()
user_repository: UserRepository = FakeUsers()
orchestrator: AgentOrchestrator = FakeOrchestrator()


async def submit(
    store: FakeStore,
    session_id: UUID,
    key: str = "key-0001",
    content: str = "question",
    user_id: str = "alice",
) -> Run:
    return await store.create_run(session_id, user_id, key, "agentic", content)


async def claimed_run(store: FakeStore, session_id: UUID, key: str = "key-0001") -> Claim:
    run = await submit(store, session_id, key)
    await store.record_screen(run.run_id, passed=True)
    claim = await store.claim(run.run_id)
    assert claim is not None
    return claim


def test_fakes_type_check_against_ports() -> None:
    stdout, stderr, status = mypy_api.run([__file__])
    assert status == 0, stdout + stderr


def test_session_models() -> None:
    assert AgentContext().messages == []
    with pytest.raises(ValidationError):
        SessionMessage.model_validate({"role": "system", "content": "x", "created_at": NOW})
    with pytest.raises(ValidationError):
        LoadedSession(session_id=uuid4(), user_id="", created_at=NOW)


def test_run_model() -> None:
    fields = {
        "run_id": uuid4(),
        "session_id": uuid4(),
        "idempotency_key": "key-0001",
        "mode": "agentic",
        "created_at": NOW,
    }
    run = Run.model_validate(fields)
    assert (run.status, run.screened, run.attempts) == (RunStatus.QUEUED, False, 0)
    for invalid in (
        {"tokens": -1},
        {"attempts": -1},
        {"est_cost_usd": Decimal(-1)},
        {"idempotency_key": "short"},
    ):
        with pytest.raises(ValidationError):
            Run.model_validate(fields | invalid)


def test_claim_model_requires_a_question() -> None:
    run = Run(
        run_id=uuid4(), session_id=uuid4(), idempotency_key="key-0001", mode="agentic", created_at=NOW
    )
    with pytest.raises(ValidationError):
        Claim(run=run, lease_token=uuid4(), question="")


@pytest.mark.asyncio
async def test_retriever() -> None:
    result = await retriever.search(SearchLiteratureInput(query="statins"))
    assert result.passages == []


@pytest.mark.asyncio
async def test_load_enforces_ownership() -> None:
    store = FakeStore()
    session_id = store.add_session()
    assert await store.load(session_id, "alice") is not None
    assert await store.load(session_id, "bob") is None
    assert await store.load(uuid4(), "alice") is None
    assert await store.load_agent_context(session_id, "bob") is None
    assert await store.load_agent_context(uuid4(), "alice") is None


# Submission


@pytest.mark.asyncio
async def test_create_run_stores_the_question_with_the_run() -> None:
    store = FakeStore()
    session_id = store.add_session()
    await submit(store, session_id, content="what is tirzepatide?")
    loaded = await store.load(session_id, "alice")
    assert loaded is not None
    assert [(m.role, m.content) for m in loaded.messages] == [("user", "what is tirzepatide?")]


@pytest.mark.asyncio
async def test_create_run_same_payload_returns_same_run() -> None:
    store = FakeStore()
    session_id = store.add_session()
    first = await submit(store, session_id)
    assert await submit(store, session_id) == first
    loaded = await store.load(session_id, "alice")
    assert loaded is not None
    assert len(loaded.messages) == 1
    other_key = await submit(store, session_id, key="key-0002")
    other_session = await submit(store, store.add_session())
    assert len({first.run_id, other_key.run_id, other_session.run_id}) == 3


@pytest.mark.asyncio
async def test_create_run_different_payload_conflicts() -> None:
    store = FakeStore()
    session_id = store.add_session()
    first = await submit(store, session_id)
    with pytest.raises(IdempotencyConflictError):
        await store.create_run(session_id, "alice", "key-0001", "baseline", "question")
    with pytest.raises(IdempotencyConflictError):
        await submit(store, session_id, content="another question")
    assert await store.get(first.run_id) == first
    assert await submit(store, session_id) == first


# Quota and kill switch


@pytest.mark.asyncio
async def test_user_quota_rejects_without_creating_anything() -> None:
    store = FakeStore(user_limit=1)
    session_id = store.add_session()
    await submit(store, session_id)
    with pytest.raises(QuotaExceededError):
        await submit(store, session_id, key="key-0002")
    loaded = await store.load(session_id, "alice")
    assert loaded is not None
    assert len(loaded.messages) == 1


@pytest.mark.asyncio
async def test_replay_is_not_charged() -> None:
    store = FakeStore(user_limit=2)
    session_id = store.add_session()
    first = await submit(store, session_id)
    assert await submit(store, session_id) == first
    await submit(store, session_id, key="key-0002")  # second unit is still free
    assert await submit(store, session_id) == first  # replay works at the limit


@pytest.mark.asyncio
async def test_conflict_is_not_charged() -> None:
    store = FakeStore(user_limit=2)
    session_id = store.add_session()
    await submit(store, session_id)
    with pytest.raises(IdempotencyConflictError):
        await submit(store, session_id, content="another question")
    await submit(store, session_id, key="key-0002")


@pytest.mark.asyncio
async def test_global_quota_spans_users() -> None:
    store = FakeStore(global_limit=1)
    await submit(store, store.add_session("alice"))
    with pytest.raises(QuotaExceededError):
        await submit(store, store.add_session("bob"), user_id="bob")


@pytest.mark.asyncio
async def test_quota_resets_on_the_next_utc_day() -> None:
    store = FakeStore(user_limit=1)
    session_id = store.add_session()
    await submit(store, session_id)
    store.now += timedelta(days=1)
    await submit(store, session_id, key="key-0002")


@pytest.mark.asyncio
async def test_kill_switch_setting() -> None:
    store = FakeStore()
    assert not await store.kill_switch_engaged()
    store.kill_switch = True
    assert await store.kill_switch_engaged()


@pytest.mark.asyncio
async def test_kill_switch_stops_a_queued_run_from_starting() -> None:
    store = FakeStore()
    run = await submit(store, store.add_session())
    screened = await store.record_screen(run.run_id, passed=True)
    store.kill_switch = True
    with pytest.raises(KillSwitchEngagedError):
        await store.claim(run.run_id)
    assert await store.get(run.run_id) == screened


# Screening and claiming


@pytest.mark.asyncio
async def test_unscreened_run_cannot_be_claimed() -> None:
    store = FakeStore()
    run = await submit(store, store.add_session())
    assert await store.claim(run.run_id) is None


@pytest.mark.asyncio
async def test_failed_screen_blocks_the_run_for_good() -> None:
    store = FakeStore()
    run = await submit(store, store.add_session())
    blocked = await store.record_screen(run.run_id, passed=False)
    assert blocked is not None
    assert blocked.status is RunStatus.BLOCKED
    assert await store.record_screen(run.run_id, passed=True) == blocked
    assert await store.claim(run.run_id) is None


@pytest.mark.asyncio
async def test_record_screen_unknown_run() -> None:
    assert await FakeStore().record_screen(uuid4(), passed=True) is None


@pytest.mark.asyncio
async def test_claim_returns_the_question() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    assert claim.question == "question"
    assert (claim.run.status, claim.run.attempts) == (RunStatus.RUNNING, 1)


@pytest.mark.asyncio
async def test_only_one_caller_can_hold_a_run() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    assert await store.claim(claim.run.run_id) is None


@pytest.mark.asyncio
async def test_claim_unknown_run() -> None:
    assert await FakeStore().claim(uuid4()) is None


# Leases and recovery


@pytest.mark.asyncio
async def test_renew_keeps_the_lease() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    store.now += LEASE / 2
    await store.renew(claim.run.run_id, claim.lease_token)
    store.now += LEASE * 3 / 4
    assert await store.claim(claim.run.run_id) is None


@pytest.mark.asyncio
async def test_expired_lease_cannot_be_renewed() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    store.now += LEASE
    with pytest.raises(LeaseLostError):
        await store.renew(claim.run.run_id, claim.lease_token)


@pytest.mark.asyncio
async def test_interrupted_run_resumes_without_duplicates() -> None:
    store = FakeStore()
    session_id = store.add_session()
    first = await claimed_run(store, session_id)
    store.now += LEASE
    replay = await submit(store, session_id)
    assert replay.run_id == first.run.run_id
    second = await store.claim(replay.run_id)
    assert second is not None
    assert second.run.attempts == 2
    assert second.lease_token != first.lease_token
    loaded = await store.load(session_id, "alice")
    assert loaded is not None
    assert len(loaded.messages) == 1


@pytest.mark.asyncio
async def test_stale_worker_cannot_finish_a_reclaimed_run() -> None:
    store = FakeStore()
    session_id = store.add_session()
    first = await claimed_run(store, session_id)
    store.now += LEASE
    second = await store.claim(first.run.run_id)
    assert second is not None
    with pytest.raises(LeaseLostError):
        await store.update_status(
            first.run.run_id, first.lease_token, result_for(first.run.run_id, RunStatus.SUCCEEDED)
        )
    assert await store.get(first.run.run_id) == second.run


@pytest.mark.asyncio
async def test_run_fails_when_no_attempts_remain() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    store.now += LEASE
    assert await store.claim(claim.run.run_id) is not None
    store.now += LEASE
    assert await store.claim(claim.run.run_id) is None
    run = await store.get(claim.run.run_id)
    assert run is not None
    assert run.status is RunStatus.FAILED


# Finishing


@pytest.mark.asyncio
async def test_update_status_saves_status_and_answer_together() -> None:
    store = FakeStore()
    session_id = store.add_session()
    claim = await claimed_run(store, session_id)
    result = result_for(claim.run.run_id, RunStatus.SUCCEEDED)
    run = await store.update_status(claim.run.run_id, claim.lease_token, result)
    assert run.status is RunStatus.SUCCEEDED
    loaded = await store.load(session_id, "alice")
    assert loaded is not None
    assert [(m.role, m.content) for m in loaded.messages] == [
        ("user", "question"),
        ("assistant", "answer"),
    ]
    assert loaded.messages[1].result == result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [RunStatus.SUCCEEDED, RunStatus.ABSTAINED, RunStatus.BLOCKED, RunStatus.FAILED],
)
async def test_terminal_runs_cannot_change(
    status: RunStatus,
) -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    finished = await store.update_status(
        claim.run.run_id, claim.lease_token, result_for(claim.run.run_id, status)
    )
    with pytest.raises(LeaseLostError):
        await store.update_status(
            claim.run.run_id, claim.lease_token, result_for(claim.run.run_id, RunStatus.FAILED)
        )
    assert await store.claim(claim.run.run_id) is None
    assert await store.get(claim.run.run_id) == finished


@pytest.mark.asyncio
async def test_update_status_rejects_an_unfinished_or_foreign_result() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    with pytest.raises(ValueError):
        await store.update_status(
            claim.run.run_id, claim.lease_token, result_for(claim.run.run_id, RunStatus.RUNNING)
        )
    with pytest.raises(ValueError):
        await store.update_status(
            claim.run.run_id, claim.lease_token, result_for(uuid4(), RunStatus.SUCCEEDED)
        )
    assert await store.get(claim.run.run_id) == claim.run


@pytest.mark.asyncio
async def test_get_run() -> None:
    store = FakeStore()
    run = await submit(store, store.add_session())
    assert await store.get(run.run_id) == run
    assert await store.get(uuid4()) is None


# Agent context


@pytest.mark.asyncio
async def test_agent_context_excludes_blocked_failed_and_unfinished_runs() -> None:
    store = FakeStore()
    session_id = store.add_session()

    blocked_by_g5 = await submit(store, session_id, key="key-g5-blocked", content="injection")
    await store.record_screen(blocked_by_g5.run_id, passed=False)

    async def run_to(key: str, content: str, status: RunStatus, answer: str | None) -> None:
        run = await submit(store, session_id, key=key, content=content)
        await store.record_screen(run.run_id, passed=True)
        claim = await store.claim(run.run_id)
        assert claim is not None
        result = result_for(run.run_id, status, answer or "")
        await store.update_status(run.run_id, claim.lease_token, result)

    await run_to("key-succeeded", "good question", RunStatus.SUCCEEDED, "good answer")
    await run_to("key-abstained", "obscure question", RunStatus.ABSTAINED, "no evidence")
    await run_to("key-g7-blocked", "bad output", RunStatus.BLOCKED, None)
    await run_to("key-failed", "crashed", RunStatus.FAILED, None)
    await submit(store, session_id, key="key-unscreened", content="not screened yet")
    running = await submit(store, session_id, key="key-running", content="in flight")
    await store.record_screen(running.run_id, passed=True)
    assert await store.claim(running.run_id) is not None

    context = await store.load_agent_context(session_id, "alice")
    assert context is not None
    assert [m.content for m in context.messages] == [
        "good question",
        "good answer",
        "obscure question",
        "no evidence",
    ]
    loaded = await store.load(session_id, "alice")
    assert loaded is not None
    assert "injection" in [m.content for m in loaded.messages]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["baseline", "agentic"])
async def test_orchestrator_yields_retrieved_ids_before_the_draft(
    mode: Literal["baseline", "agentic"],
) -> None:
    run = orchestrator.run(uuid4(), mode, "question", AgentContext(), LIMITS)
    events = [e async for e in run]
    assert events == [RetrievedEvent(passage_ids=[7]), DraftResult(answer=f"{mode} answer")]


# Evidence


def store_with_passages(*passage_ids: int) -> FakeStore:
    store = FakeStore()
    for passage_id in passage_ids:
        store.indexed[passage_id] = CitablePassage(
            passage_id=passage_id,
            document_id="PMC123456",
            section="results",
            source_url=HttpUrl("https://europepmc.org/article/PMC/PMC123456"),
            text="text",
        )
    return store


@pytest.mark.asyncio
async def test_resolve_requires_indexed_and_recorded() -> None:
    store = store_with_passages(7, 8)
    claim = await claimed_run(store, store.add_session())
    await store.record(claim.run.run_id, claim.lease_token, [7, 999])
    # 8 is indexed but was not retrieved; 999 was recorded but is not indexed.
    assert set(await store.resolve(claim.run.run_id, [7, 8, 999])) == {7}


@pytest.mark.asyncio
async def test_evidence_is_scoped_to_its_run() -> None:
    store = store_with_passages(7)
    session_id = store.add_session()
    first = await claimed_run(store, session_id)
    second = await claimed_run(store, session_id, key="key-0002")
    await store.record(first.run.run_id, first.lease_token, [7])
    assert await store.resolve(second.run.run_id, [7]) == {}


@pytest.mark.asyncio
async def test_record_is_idempotent() -> None:
    store = store_with_passages(7)
    claim = await claimed_run(store, store.add_session())
    await store.record(claim.run.run_id, claim.lease_token, [7])
    await store.record(claim.run.run_id, claim.lease_token, [7])
    assert set(await store.resolve(claim.run.run_id, [7])) == {7}


@pytest.mark.asyncio
async def test_record_requires_the_current_lease() -> None:
    store = store_with_passages(7)
    claim = await claimed_run(store, store.add_session())
    with pytest.raises(LeaseLostError):
        await store.record(claim.run.run_id, uuid4(), [7])
    assert await store.resolve(claim.run.run_id, [7]) == {}


@pytest.mark.asyncio
async def test_reclaim_discards_the_earlier_attempts_evidence() -> None:
    store = store_with_passages(7, 8)
    first = await claimed_run(store, store.add_session())
    await store.record(first.run.run_id, first.lease_token, [7])
    store.now += LEASE
    second = await store.claim(first.run.run_id)
    assert second is not None
    assert await store.resolve(first.run.run_id, [7]) == {}
    with pytest.raises(LeaseLostError):
        await store.record(first.run.run_id, first.lease_token, [8])
    assert await store.resolve(first.run.run_id, [8]) == {}


# Usage


@pytest.mark.asyncio
async def test_usage_accumulates_across_attempts() -> None:
    store = FakeStore()
    first = await claimed_run(store, store.add_session())
    await store.add_usage(first.run.run_id, first.lease_token, 100, Decimal("0.05"))
    store.now += LEASE
    second = await store.claim(first.run.run_id)
    assert second is not None
    run = await store.add_usage(first.run.run_id, second.lease_token, 200, Decimal("0.10"))
    assert (run.tokens, run.est_cost_usd) == (300, Decimal("0.15"))


@pytest.mark.asyncio
async def test_add_usage_requires_the_current_lease() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    with pytest.raises(LeaseLostError):
        await store.add_usage(claim.run.run_id, uuid4(), 100, Decimal("0.05"))
    assert await store.get(claim.run.run_id) == claim.run


def test_run_limits_must_be_positive() -> None:
    for field in RunLimits.model_fields:
        with pytest.raises(ValidationError):
            RunLimits.model_validate(LIMITS.model_dump() | {field: 0})


# Stored results and events


@pytest.mark.parametrize(
    ("role", "has_result", "valid"),
    [
        ("user", False, True),
        ("assistant", True, True),
        ("user", True, False),
        ("assistant", False, False),
    ],
)
def test_only_assistant_messages_have_a_result(role: str, has_result: bool, valid: bool) -> None:
    result = result_for(uuid4(), RunStatus.ABSTAINED) if has_result else None
    data = {"role": role, "content": "x", "created_at": NOW, "result": result}
    if valid:
        SessionMessage.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            SessionMessage.model_validate(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [RunStatus.SUCCEEDED, RunStatus.ABSTAINED, RunStatus.BLOCKED, RunStatus.FAILED],
)
async def test_get_result_returns_the_outcome(status: RunStatus) -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    assert await store.get_result(claim.run.run_id) is None
    result = result_for(claim.run.run_id, status)
    await store.update_status(claim.run.run_id, claim.lease_token, result)
    assert await store.get_result(claim.run.run_id) == result


@pytest.mark.asyncio
async def test_get_result_unknown_run() -> None:
    assert await FakeStore().get_result(uuid4()) is None


@pytest.mark.asyncio
async def test_events_are_numbered_across_attempts() -> None:
    store = FakeStore()
    first = await claimed_run(store, store.add_session())
    run_id = first.run.run_id
    stage = await store.append(run_id, first.lease_token, StageEvent(stage=Stage.SEARCHING))
    store.now += LEASE
    second = await store.claim(run_id)
    assert second is not None
    tool = await store.append(
        run_id, second.lease_token, ToolEvent(tool=ToolName.SEARCH_LITERATURE, latency_ms=12)
    )
    assert [(e.seq, e.type) for e in (stage, tool)] == [(0, "stage"), (1, "tool")]
    assert await store.list_events(run_id) == [stage, tool]


@pytest.mark.asyncio
async def test_append_requires_the_current_lease() -> None:
    store = FakeStore()
    claim = await claimed_run(store, store.add_session())
    with pytest.raises(LeaseLostError):
        await store.append(claim.run.run_id, uuid4(), StageEvent(stage=Stage.SEARCHING))
    assert await store.list_events(claim.run.run_id) == []


# Source viewer


@pytest.mark.asyncio
async def test_source_viewer_returns_only_cited_passages() -> None:
    store = store_with_passages(7, 8)
    claim = await claimed_run(store, store.add_session())
    run_id = claim.run.run_id
    await store.record(run_id, claim.lease_token, [7, 8])
    assert await store.get_cited_passage(run_id, 7) is None  # nothing released yet
    await store.update_status(run_id, claim.lease_token, result_for(run_id, RunStatus.SUCCEEDED))
    assert await store.get_cited_passage(run_id, 7) == store.indexed[7]
    assert await store.get_cited_passage(run_id, 8) is None  # retrieved, not cited
    del store.indexed[7]
    assert await store.get_cited_passage(run_id, 7) is None  # removed by re-ingestion


# Sessions, users, audit and screening


@pytest.mark.asyncio
async def test_create_session_is_owned_by_its_creator() -> None:
    store = FakeStore()
    created = await store.create("alice")
    assert await store.load(created.session_id, "alice") is not None
    assert await store.load(created.session_id, "bob") is None


@pytest.mark.asyncio
async def test_user_upsert_updates_email_and_keeps_role() -> None:
    users = FakeUsers()
    await users.upsert("sub-1", "old@example.com")
    users.users["sub-1"] = ("old@example.com", "admin")
    await users.upsert("sub-1", "new@example.com")
    assert users.users == {"sub-1": ("new@example.com", "admin")}


@pytest.mark.asyncio
async def test_audit_log_records_events() -> None:
    audit = FakeAuditLog()
    session_id = uuid4()
    await audit.record("authentication_failed")
    await audit.record("ownership_denied", user_id="bob", session_id=session_id)
    assert audit.events == [
        ("authentication_failed", None, None, None),
        ("ownership_denied", "bob", session_id, None),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "passed"), [("a question", True), ("flag me", False)])
async def test_screener_verdicts(text: str, passed: bool) -> None:
    assert await screener.screen_prompt(text) is passed
    assert await screener.screen_response(text) is passed


@pytest.mark.asyncio
async def test_unavailable_screener_raises() -> None:
    down = FakeScreener(available=False)
    with pytest.raises(ScreeningUnavailableError):
        await down.screen_prompt("a question")
    with pytest.raises(ScreeningUnavailableError):
        await down.screen_response("an answer")
