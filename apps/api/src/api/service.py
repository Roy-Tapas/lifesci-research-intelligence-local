"""Gate orchestration. Pure application logic over the ports in core.ports: no SQL, no SDK.

Order for a new question: G1 (identity dependency), G2 session ownership, G3 kill switch, G4
validation, G3 quota in the transaction that creates the run, G5 screen. Order for a stream: G1,
G2, G3 kill switch, then claim; the claim holder runs the agent and applies G6 and G7.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from uuid import UUID

from core.contracts import (
    AgentContext,
    Claim,
    DraftResult,
    MessageAccepted,
    MessageRequest,
    ResearchResult,
    RetrievedEvent,
    Run,
    RunEvent,
    RunStatus,
    StageEvent,
    ToolEvent,
    UsageEvent,
)
from core.errors import (
    IdempotencyConflictError,
    KillSwitchEngagedError,
    LeaseLostError,
    QuotaExceededError,
    ScreeningUnavailableError,
)
from core.gates import (
    CitationDecision,
    budget_exceeded,
    check_citations,
    g6_diagnosis,
    text_to_screen,
)
from pydantic import ValidationError

from api import errors
from api.adapters.agent_http import AgentRunError
from api.deps import Deps

log = logging.getLogger("api.gates")


class BudgetExceededError(Exception):
    """The run's recorded usage is above a ceiling."""


async def require_session(deps: Deps, user_id: str, session_id: UUID) -> None:
    """Gate G2 for a session. Missing and not-owned are indistinguishable, and audited."""
    if await deps.sessions.load(session_id, user_id) is None:
        await deps.audit.record("ownership_denied", user_id, session_id=session_id)
        raise errors.not_found()


async def require_run(deps: Deps, user_id: str, run_id: UUID) -> Run:
    """Gate G2 for a run: it must belong to a session the user owns."""
    run = await deps.runs.get(run_id)
    if run is None or await deps.sessions.load(run.session_id, user_id) is None:
        await deps.audit.record(
            "ownership_denied", user_id, session_id=None if run is None else run.session_id,
            run_id=run_id,
        )  # fmt: skip
        raise errors.not_found()
    return run


async def require_kill_switch_off(deps: Deps) -> None:
    """Gate G3, first part."""
    if await deps.quota.kill_switch_engaged():
        raise errors.kill_switch()


def parse_message(raw: bytes) -> MessageRequest:
    """Gate G4. The error never carries the input."""
    try:
        return MessageRequest.model_validate_json(raw)
    except ValidationError:
        raise errors.validation_error() from None


async def submit_message(
    deps: Deps, user_id: str, session_id: UUID, raw_body: bytes
) -> MessageAccepted:
    await require_session(deps, user_id, session_id)  # G2
    await require_kill_switch_off(deps)  # G3, before the body is parsed
    request = parse_message(raw_body)  # G4
    try:  # G3, quota, with the run and the user message in one transaction
        run = await deps.runs.create_run(
            session_id, user_id, request.idempotency_key, request.mode, request.content
        )
    except IdempotencyConflictError:
        raise errors.idempotency_conflict() from None
    except QuotaExceededError:
        raise errors.quota_exceeded() from None
    if not run.screened:  # G5, unless this run already has a verdict
        try:
            passed = await deps.screener.screen_prompt(request.content)
        except ScreeningUnavailableError:
            raise errors.screening_unavailable() from None
        run = await deps.runs.record_screen(run.run_id, passed) or run
    return MessageAccepted(run_id=run.run_id, status=run.status)


def failed_result(run_id: UUID) -> ResearchResult:
    return ResearchResult(run_id=run_id, status=RunStatus.FAILED)


def result_of(run_id: UUID, decision: CitationDecision) -> ResearchResult:
    return ResearchResult(
        run_id=run_id,
        status=decision.status,
        answer=decision.answer,
        citations=decision.citations,
        limitations=decision.limitations,
    )


async def release_decision(
    deps: Deps, run_id: UUID, draft: DraftResult
) -> ResearchResult:
    """Gates G6 and G7. Returns the result that may be stored and shown."""
    sources = await deps.evidence.resolve(
        run_id, {c.passage_id for c in draft.citations}
    )
    decision = check_citations(draft, sources)  # G6
    if decision.status is RunStatus.BLOCKED:
        log.warning("G6 blocked run %s: %s", run_id, g6_diagnosis(draft, sources))
    if decision.status is not RunStatus.SUCCEEDED:
        # blocked: no content. abstained: the fixed message, no model text, nothing for G7.
        return result_of(run_id, decision)
    try:
        passed = await deps.screener.screen_response(text_to_screen(decision))  # G7
    except ScreeningUnavailableError:
        return failed_result(run_id)
    if not passed:
        return ResearchResult(run_id=run_id, status=RunStatus.BLOCKED)
    return result_of(run_id, decision)


def error_event(run_id: UUID, seq: int) -> RunEvent:
    """This stream ended without an outcome. Does not change the run's status."""
    return RunEvent(run_id=run_id, seq=seq, type="error")


async def execute_run(
    deps: Deps, claim: Claim, user_id: str, after_seq: int = -1
) -> AsyncIterator[RunEvent]:
    """Run the agent under the lease in claim, then G6, G7 and the final status."""
    run, token = claim.run, claim.lease_token
    run_id = run.run_id
    settings = deps.settings
    loop = asyncio.get_running_loop()
    stored = await deps.run_events.list_events(run_id)  # events of earlier attempts
    for old in stored:
        if old.seq > after_seq:
            yield old
    next_seq = stored[-1].seq + 1 if stored else 0
    deadline = loop.time() + settings.deadline_seconds
    result: ResearchResult | None = None
    try:
        context = (
            await deps.sessions.load_agent_context(run.session_id, user_id)
            or AgentContext()
        )
        events: AsyncGenerator[object, None] = deps.orchestrator.run(  # type: ignore[assignment]
            run_id, run.mode, claim.question, context, settings.limits
        )
        draft: DraftResult | None = None
        try:
            while draft is None:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    event = await asyncio.wait_for(anext(events), remaining)
                except StopAsyncIteration:
                    break
                await deps.runs.renew(run_id, token)
                if isinstance(event, StageEvent | ToolEvent):
                    public = await deps.run_events.append(run_id, token, event)
                    next_seq = public.seq + 1
                    yield public
                elif isinstance(event, RetrievedEvent):
                    # Stored before the next event is read, so every id precedes the draft.
                    await deps.evidence.record(run_id, token, event.passage_ids)
                elif isinstance(event, UsageEvent):
                    updated = await deps.runs.add_usage(
                        run_id, token, event.tokens, event.est_cost_usd
                    )
                    if budget_exceeded(updated, settings.limits):
                        raise BudgetExceededError
                elif isinstance(event, DraftResult):
                    draft = event
        finally:
            await events.aclose()
        if draft is None:
            raise AgentRunError("no draft")
        result = await release_decision(deps, run_id, draft)
    except LeaseLostError:
        yield error_event(run_id, next_seq)
        return
    except Exception as exc:  # noqa: BLE001  agent error, timeout, ceiling, store failure: all fail the run
        # Only the exception type and, for agent errors, our own fixed message or reason code.
        detail = str(exc) if isinstance(exc, AgentRunError) else ""
        log.warning("run %s failed: %s %s", run_id, type(exc).__name__, detail)
        result = failed_result(run_id)
    try:
        await deps.runs.update_status(run_id, token, result)
    except LeaseLostError:
        yield error_event(run_id, next_seq)
        return
    yield RunEvent(run_id=run_id, seq=next_seq, type="final", result=result)


async def follow_run(
    deps: Deps, run_id: UUID, user_id: str, after_seq: int = -1
) -> AsyncIterator[RunEvent]:
    """Stream the stored events of a run that this connection did not claim.

    Waits while another worker holds a live lease. If that lease expires, claims the run.
    """
    loop = asyncio.get_running_loop()
    give_up = loop.time() + deps.settings.tail_max_seconds
    last = after_seq
    while True:
        result = await deps.runs.get_result(
            run_id
        )  # first: events are complete once it is set
        events = await deps.run_events.list_events(run_id)
        for event in events:
            if event.seq > last:
                yield event
                last = event.seq
        next_seq = events[-1].seq + 1 if events else 0
        if result is not None:
            if next_seq > after_seq:
                yield RunEvent(run_id=run_id, seq=next_seq, type="final", result=result)
            return
        run = await deps.runs.get(run_id)
        if run is None or (run.status is RunStatus.QUEUED and not run.screened):
            yield error_event(run_id, next_seq)
            return
        try:
            claim = await deps.runs.claim(run_id)
        except KillSwitchEngagedError:
            yield error_event(run_id, next_seq)
            return
        if claim is not None:
            async for event in execute_run(deps, claim, user_id, last):
                yield event
            return
        if loop.time() > give_up:
            yield error_event(run_id, next_seq)
            return
        await asyncio.sleep(deps.settings.tail_poll_seconds)


async def stream_run(
    deps: Deps, run_id: UUID, user_id: str, claim: Claim | None, after_seq: int
) -> AsyncIterator[RunEvent]:
    if claim is not None:
        async for event in execute_run(deps, claim, user_id, after_seq):
            yield event
    else:
        async for event in follow_run(deps, run_id, user_id, after_seq):
            yield event
