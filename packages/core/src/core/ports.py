"""Interfaces between the API, retrieval, persistence and the agent runtime."""

from collections.abc import AsyncIterator, Collection
from decimal import Decimal
from typing import Literal, Protocol
from uuid import UUID

from core.contracts import (
    AgentContext,
    AgentEvent,
    CitablePassage,
    Claim,
    CreateSessionResponse,
    LoadedSession,
    ResearchResult,
    Run,
    RunEvent,
    RunLimits,
    StageEvent,
    ToolEvent,
)
from core.tools import SearchLiteratureInput, SearchLiteratureOutput


class KnowledgeRetriever(Protocol):
    async def search(self, req: SearchLiteratureInput) -> SearchLiteratureOutput: ...


class Screener(Protocol):
    """Model Armor, for gates G5 and G7.

    Both methods return True if the text passed and False if it was flagged, and
    raise core.errors.ScreeningUnavailableError if no verdict could be obtained.
    An adapter never turns a timeout or an error into True.
    """

    async def screen_prompt(self, text: str) -> bool:
        """Gate G5."""
        ...

    async def screen_response(self, text: str) -> bool:
        """Gate G7. text comes from core.gates.text_to_screen."""
        ...


class AuditLog(Protocol):
    async def record(
        self,
        event_type: Literal["authentication_failed", "ownership_denied"],
        user_id: str | None = None,
        session_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> None:
        """Append an audit event for gate G1 or G2.

        user_id is None when no user was verified. Takes no token, header or
        message text, so that none can be written to the audit table.
        """
        ...


class UserRepository(Protocol):
    async def upsert(self, user_id: str, email: str) -> None:
        """Create the user, or update the email of an existing one.

        user_id and email come from the verified IAP JWT (G1). Does not change the
        role of an existing user.
        """
        ...


class SessionRepository(Protocol):
    """Creates and reads sessions. Messages are written by RunRepository, with their run."""

    async def create(self, user_id: str) -> CreateSessionResponse:
        """Create an empty session owned by user_id. The user must already exist."""
        ...

    async def load(self, session_id: UUID, user_id: str) -> LoadedSession | None:
        """Load a session for its owner (gate G2), with every message.

        Returns None if the session does not exist or user_id does not own it, so
        callers cannot tell the two cases apart. For display to the owner. Never
        pass these messages to the agent: use load_agent_context.
        """
        ...

    async def load_agent_context(self, session_id: UUID, user_id: str) -> AgentContext | None:
        """Load the history that may be given to the agent, for the owner.

        Includes only messages whose run is succeeded or abstained, so that a
        question blocked by G5, G6 or G7 cannot re-enter as history. A summary
        must have been built from such messages only.

        Returns None under the same conditions as load.
        """
        ...


class QuotaRepository(Protocol):
    """The kill switch (gate G3).

    Daily quota is not reserved here: RunRepository.create_run reserves it in the
    same transaction that creates the run.
    """

    async def kill_switch_engaged(self) -> bool:
        """Return the current setting. Must not be cached across requests."""
        ...


class RunRepository(Protocol):
    """Runs and their messages.

    The only legal status transitions are:

    - queued -> blocked, by record_screen when G5 fails
    - queued -> running, by claim, once G5 has passed
    - running -> running, by claim, when the previous lease has expired
    - running -> failed, by claim, when the lease has expired and no attempts remain
    - running -> succeeded, abstained, blocked or failed, by update_status

    succeeded, abstained, blocked and failed are terminal. Lease duration, maximum
    attempts and quota limits are configuration of the adapter. Every method is
    atomic, and time comparisons use the database clock.
    """

    async def create_run(
        self,
        session_id: UUID,
        user_id: str,
        idempotency_key: str,
        mode: Literal["baseline", "agentic"],
        content: str,
    ) -> Run:
        """Create a queued, unscreened run, idempotently on (session_id, idempotency_key).

        For a new pair, one transaction reserves one question from the user's and
        the global quota for the current UTC day, inserts the run and inserts
        content as the run's user message. If either limit is reached, raises
        core.errors.QuotaExceededError and none of the three happens.

        If the pair was already used with the same mode and content, returns the
        existing run unchanged and reserves nothing, even when the quota is used
        up. If mode or content differs, raises core.errors.IdempotencyConflictError
        and changes nothing. Content is compared exactly, through a stored SHA-256
        of its UTF-8 bytes.

        Of concurrent calls with the same pair, at most one creates a run.
        Does not check session ownership. Call SessionRepository.load first.
        """
        ...

    async def record_screen(self, run_id: UUID, passed: bool) -> Run | None:
        """Record the verdict of gate G5.

        Applies only to a queued, unscreened run: a pass makes it claimable and a
        failure makes it blocked. Otherwise returns the run unchanged, so the first
        verdict stands. Returns None if the run does not exist.
        """
        ...

    async def claim(self, run_id: UUID) -> Claim | None:
        """Take the right to execute a run.

        Succeeds if the run is queued and has passed G5, or if it is running with
        an expired lease and attempts remain. A successful claim sets the run to
        running, increments attempts, issues a new lease token and deletes any
        app.evidence_refs left by an earlier attempt. Recorded usage is kept.

        Returns None if the run cannot be executed by this caller: it does not
        exist, is unscreened, is running under a live lease or is terminal. A run
        with an expired lease and no attempts left is set to failed, and None is
        returned.

        Raises core.errors.KillSwitchEngagedError, changing nothing, if the kill
        switch is on. Does not check ownership.
        """
        ...

    async def renew(self, run_id: UUID, lease_token: UUID) -> None:
        """Extend a live lease. Raises core.errors.LeaseLostError otherwise."""
        ...

    async def add_usage(
        self, run_id: UUID, lease_token: UUID, tokens: int, est_cost_usd: Decimal
    ) -> Run:
        """Add tokens and cost to the run's totals, and return the updated run.

        Totals cover every attempt, so a resumed run does not get a new budget.
        Raises core.errors.LeaseLostError, changing nothing, unless lease_token is
        the run's current token and the lease is live.
        """
        ...

    async def update_status(self, run_id: UUID, lease_token: UUID, result: ResearchResult) -> Run:
        """Finish a running run with result, and release its lease.

        One transaction sets the run's status to result.status and, for succeeded
        and abstained, inserts the run's assistant message with result.answer as
        its content and result stored beside it. result must have a terminal
        status and this run_id, else ValueError.

        Raises core.errors.LeaseLostError, changing nothing, unless lease_token is
        the run's current token and the lease is live.
        """
        ...

    async def get(self, run_id: UUID) -> Run | None:
        """Return the run, or None if it does not exist.

        Does not check ownership. For gate G2, check the run's session_id with
        SessionRepository.load before returning anything to a user.
        """
        ...

    async def get_result(self, run_id: UUID) -> ResearchResult | None:
        """Return the outcome of a finished run.

        The stored result for succeeded and abstained, and a result with a status
        and no content for blocked and failed. None if the run does not exist or
        has not finished. Does not check ownership.
        """
        ...


class RunEventRepository(Protocol):
    """Stored progress events, so that a reconnecting client can catch up."""

    async def append(
        self, run_id: UUID, lease_token: UUID, event: StageEvent | ToolEvent
    ) -> RunEvent:
        """Build the user-facing progress event for event, store it and return it.

        Assigns the next seq for the run, continuing across attempts. Raises
        core.errors.LeaseLostError, storing nothing, unless the lease is held.
        """
        ...

    async def list_events(self, run_id: UUID) -> list[RunEvent]:
        """Return the run's stored events in seq order. Does not check ownership."""
        ...


class EvidenceRepository(Protocol):
    """The passages retrieved in each run (app.evidence_refs), for G6 and the source viewer."""

    async def record(
        self, run_id: UUID, lease_token: UUID, passage_ids: Collection[int]
    ) -> None:
        """Record passage IDs as retrieved in this run. Idempotent per ID.

        run_id and lease_token come from the caller's claim, never from the agent
        event. Raises core.errors.LeaseLostError, recording nothing, unless
        lease_token is the run's current token and the lease is live. The lease
        check and the insert are atomic.
        """
        ...

    async def resolve(
        self, run_id: UUID, passage_ids: Collection[int]
    ) -> dict[int, CitablePassage]:
        """Return the given passages that are both indexed and recorded for this run.

        An ID that fails either condition is absent from the result.
        """
        ...


    async def get_cited_passage(self, run_id: UUID, passage_id: int) -> CitablePassage | None:
        """Return a passage for the source viewer.

        Returns it only if the run's released result cites passage_id and the
        passage is still indexed. None otherwise, including for a passage that was
        retrieved but not cited. Does not check ownership.
        """
        ...


class AgentOrchestrator(Protocol):
    def run(
        self,
        run_id: UUID,
        mode: Literal["baseline", "agentic"],
        question: str,
        context: AgentContext,
        limits: RunLimits,
    ) -> AsyncIterator[AgentEvent]:
        """Execute one run and yield its events, ending with one DraftResult.

        A RetrievedEvent is yielded for a tool result before that result is given
        to the model. The caller persists each RetrievedEvent before it reads the
        next event, so every retrieved ID is stored before the draft is seen. If
        persisting fails, the caller cancels the run.

        The runtime enforces limits.max_turns and limits.max_tokens in code, and
        yields a UsageEvent after every model call and every tool call that has a
        cost. The caller records usage, and cancels the run when a ceiling or
        limits.timeout_seconds is exceeded.

        Events are untrusted and are never forwarded to the user as they are.
        """
        ...
