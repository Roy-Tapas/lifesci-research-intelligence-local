"""Baseline mode as a stream of the same events the agentic runner produces.

The baseline makes one retrieval and one Claude call, plus one repair call if gate G6 would block
the first draft. It returns an internal draft with quotes;
the API's gate G6 validates it exactly as it validates an agentic draft.
"""

import asyncio
from collections.abc import AsyncIterator, Callable

import psycopg
from core.baseline import BaselineFlag
from core.contracts import DraftResult
from retrieval.embed import Embedder
from retrieval.migrate import database_url

from lifesci_agent.baseline import BaselineDrafted, draft_answer
from lifesci_agent.runner import ErrorOut, ResultOut, RetrievedOut, RunEvent, RunUsage

DraftFn = Callable[[str], BaselineDrafted]


def default_draft_fn(question: str) -> BaselineDrafted:
    """Open a connection, retrieve and ask Claude (plus one repair call if G6 would block the draft).

    Blocking: run it in a thread.
    """
    embedder = Embedder()
    with psycopg.connect(database_url()) as conn:
        return draft_answer(conn, question, embed=embedder.embed_query, repair=True)


def events_from(drafted: BaselineDrafted) -> list[RunEvent]:
    """Map a raw baseline draft to runner events. Never forwards a failure as a draft."""
    cost = float(drafted.usage.est_cost_usd)
    if drafted.failure is not None and drafted.failure is not BaselineFlag.NO_PASSAGES:
        return [
            ErrorOut(
                reason=f"baseline failed: {drafted.failure.value}",
                cost_usd=cost,
                turns=2 if drafted.repaired else 1,
            )
        ]
    events: list[RunEvent] = []
    if drafted.passages:
        events.append(
            RetrievedOut(passage_ids=[p.passage_id for p in drafted.passages])
        )
    draft = (
        DraftResult(
            answer=drafted.draft.answer,
            citations=drafted.draft.citations,
            limitations=drafted.draft.limitations,
        )
        if drafted.draft is not None
        else DraftResult(answer="no passages found")
    )
    usage = drafted.usage
    turns = 2 if drafted.repaired else 1
    events.append(
        ResultOut(
            draft=draft,
            cost_usd=cost,
            turns=turns,
            usage=RunUsage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
            ),
        )
    )
    return events


async def run_baseline(
    question: str, draft_fn: DraftFn = default_draft_fn
) -> AsyncIterator[RunEvent]:
    try:
        drafted = await asyncio.to_thread(draft_fn, question)
    except Exception as exc:  # noqa: BLE001  report the type only, never a message that may hold secrets
        yield ErrorOut(reason=f"baseline failed: {type(exc).__name__}")
        return
    for event in events_from(drafted):
        yield event
