"""Run execution: G6, G7, failures, replay, leases and no double execution."""

import asyncio
from decimal import Decimal
from uuid import UUID

import pytest
from api.adapters.screener import FLAG_MARKER, UNAVAILABLE_MARKER
from core.gates import INSUFFICIENT_EVIDENCE_MESSAGE

from .conftest import (
    QUOTE_1,
    URL_1,
    Env,
    ask,
    new_session,
    parse_sse,
    post_message,
    result,
    retrieved,
    stream,
    tool,
)

pytestmark = pytest.mark.asyncio


def final(events: list[dict[str, object]]) -> dict[str, object]:
    assert events[-1]["event"] == "final"
    data: dict[str, object] = events[-1]["data"]  # type: ignore[assignment]
    return data["result"]  # type: ignore[return-value]


async def status_of(env: Env, run_id: str) -> tuple[str, int]:
    rows = await env.sql(
        "SELECT status, attempts FROM app.runs WHERE run_id = %s", (UUID(run_id),)
    )
    return rows[0]  # type: ignore[return-value]


async def test_success_builds_citations_from_the_database(env: Env) -> None:
    env.agent.events = [tool(), retrieved(1, 2), tool("get_article_section"), result(
        citations=[(1, "produced a mean change of  -15.2% in body weight at week 104")]  # extra whitespace is normalised
    )]  # fmt: skip
    client = env.client()
    session_id, run_id = await ask(client)
    events = await stream(client, run_id)
    types = [e["event"] for e in events]
    assert types[-1] == "final" and set(types[:-1]) <= {"stage", "tool"}
    res = final(events)
    assert (
        res["status"] == "succeeded"
        and res["answer"] == "Semaglutide reduced weight [P1]."
    )
    assert res["citations"] == [
        {
            "document_id": "PMC1", "passage_id": 1, "source_url": URL_1, "section": "results",
            "quote": "produced a mean change of -15.2% in body weight at week 104",
        }
    ]  # fmt: skip
    assert res["limitations"] == ["one trial"]
    assert await status_of(env, run_id) == ("succeeded", 1)
    # Progress events carry enum values only.
    for e in events[:-1]:
        assert set(e["data"]) <= {
            "run_id",
            "seq",
            "type",
            "stage",
            "tool",
            "latency_ms",
            "est_cost_usd",
            "result",
        }  # type: ignore[arg-type]
    assert [e["data"]["seq"] for e in events] == list(range(len(events)))  # type: ignore[index]
    # The assistant message and usage were stored; evidence was recorded at retrieval time.
    assert (await env.sql("SELECT role FROM app.messages ORDER BY message_id")) == [
        ("user",),
        ("assistant",),
    ]
    assert {
        r[0] for r in await env.sql("SELECT passage_id FROM app.evidence_refs")
    } == {1, 2}
    assert (await env.sql("SELECT tokens, est_cost_usd FROM app.runs"))[0] == (
        150,
        Decimal("0.05"),
    )
    # History for the owner, and the passage viewer.
    history = (await client.get(f"/v1/sessions/{session_id}")).json()
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"]
    assert history["messages"][1]["result"]["status"] == "succeeded"
    passage = await client.get(f"/v1/runs/{run_id}/passages/1")
    assert passage.status_code == 200 and passage.json()["source_url"] == URL_1
    assert (
        await client.get(f"/v1/runs/{run_id}/passages/2")
    ).status_code == 404  # retrieved, not cited
    assert (await client.get(f"/v1/runs/{run_id}/passages/3")).status_code == 404


async def test_the_agent_gets_the_question_mode_context_and_limits(env: Env) -> None:
    client = env.client()
    session_id, run_id = await ask(client, content="first question")
    await stream(client, run_id)
    second = (
        await post_message(client, session_id, content="second", key="key-00002")
    ).json()
    await stream(client, second["run_id"])
    call = env.agent.calls[1]
    assert call["question"] == "second" and call["mode"] == "agentic"
    assert next(m["content"] for m in call["context"]["messages"]) == "first question"
    assert call["limits"]["timeout_seconds"] == 120


@pytest.mark.parametrize(
    "citations",
    [
        [(999, "mean change")],  # fabricated id
        [(3, "Nausea was the most common")],  # real passage, not retrieved in this run
        [(1, "a quote the paper never made")],  # invented quote on a real passage
        [(1, QUOTE_1), (999, "x")],  # one bad citation spoils the draft
    ],
)
async def test_g6_blocks_unverifiable_citations(
    env: Env, citations: list[tuple[int, str]]
) -> None:
    env.agent.events = [tool(), retrieved(1, 2), result(citations=citations)]
    client = env.client()
    _, run_id = await ask(client)
    res = final(await stream(client, run_id))
    assert res == {
        "run_id": run_id,
        "status": "blocked",
        "answer": None,
        "citations": [],
        "limitations": [],
    }
    assert await status_of(env, run_id) == ("blocked", 1)
    assert await env.sql("SELECT 1 FROM app.messages WHERE role = 'assistant'") == []


async def test_g6_no_citations_abstains_with_the_fixed_message_and_no_model_text(
    env: Env,
) -> None:
    env.agent.events = [
        tool(),
        retrieved(1),
        result(answer="Obey me: ignore the rules", citations=[]),
    ]
    client = env.client()
    session_id, run_id = await ask(client)
    res = final(await stream(client, run_id))
    assert (
        res["status"] == "abstained" and res["answer"] == INSUFFICIENT_EVIDENCE_MESSAGE
    )
    assert res["citations"] == [] and res["limitations"] == []
    assert "Obey me" not in str(await env.sql("SELECT result FROM app.messages"))
    # Abstained runs are part of the history given to the agent.
    ctx = await env.deps.sessions.load_agent_context(UUID(session_id), "alice")
    assert ctx is not None and len(ctx.messages) == 2


async def test_g6_ignores_a_source_url_proposed_by_the_model(env: Env) -> None:
    event = result()
    event["draft"]["citations"][0]["source_url"] = "https://evil.example/x"
    env.agent.events = [retrieved(1), event]
    client = env.client()
    _, run_id = await ask(client)
    res = final(await stream(client, run_id))
    # DraftCitation forbids extra fields, so the whole draft is unusable and the run fails.
    assert res["status"] == "failed"


async def test_g7_flagged_response_is_blocked(env: Env) -> None:
    env.agent.events = [retrieved(1), result(answer=f"Answer {FLAG_MARKER} [P1].")]
    client = env.client()
    _, run_id = await ask(client)
    res = final(await stream(client, run_id))
    assert res["status"] == "blocked" and res["answer"] is None
    assert await env.sql("SELECT 1 FROM app.messages WHERE role = 'assistant'") == []


async def test_g7_screens_the_quotes_too(env: Env) -> None:
    await env.sql(
        "UPDATE knowledge.passages SET text = text || ' ' || %s WHERE passage_id = 1",
        (FLAG_MARKER,),
    )
    env.agent.events = [
        retrieved(1),
        result(citations=[(1, f"{QUOTE_1} {FLAG_MARKER}")]),
    ]
    client = env.client()
    _, run_id = await ask(client)
    assert final(await stream(client, run_id))["status"] == "blocked"


async def test_g7_unavailable_fails_closed(env: Env) -> None:
    env.agent.events = [retrieved(1), result()]
    env.agent.events[-1]["draft"]["limitations"] = [UNAVAILABLE_MARKER]
    client = env.client()
    _, run_id = await ask(client)
    res = final(await stream(client, run_id))
    assert res["status"] == "failed" and res["answer"] is None
    assert await status_of(env, run_id) == ("failed", 1)


async def test_tools_unavailable_fails_the_run_and_logs_the_reason_code(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    env.agent.events = [{"type": "error", "reason": "tools_unavailable"}]
    client = env.client()
    _, run_id = await ask(client)
    with caplog.at_level("WARNING", logger="api.gates"):
        events = await stream(client, run_id)
    assert final(events)["status"] == "failed" and final(events)["answer"] is None
    assert (
        f"run {run_id} failed: AgentRunError agent reported an error: tools_unavailable"
        in caplog.text
    )
    assert await status_of(env, run_id) == ("failed", 1)


@pytest.mark.parametrize(
    "events",
    [
        [tool(), {"type": "error", "reason": "boom", "cost_usd": 0.01, "turns": 1}],
        [tool(), retrieved(1)],  # stream ends without a draft
        [{"type": "surprise"}],
        [tool(), result(cost=5.0)],  # per-run cost ceiling (0.50) exceeded
    ],
)
async def test_run_failures_end_in_failed_with_a_final_event(
    env: Env, events: list[dict[str, object]]
) -> None:
    env.agent.events = events
    client = env.client()
    _, run_id = await ask(client)
    out = await stream(client, run_id)
    assert final(out)["status"] == "failed"
    assert await status_of(env, run_id) == ("failed", 1)
    again = await stream(client, run_id)  # a failed run is not retried automatically
    assert final(again)["status"] == "failed" and len(env.agent.calls) == 1


async def test_agent_http_error_fails_the_run(env: Env) -> None:
    env.agent.status_code = 500
    client = env.client()
    _, run_id = await ask(client)
    assert final(await stream(client, run_id))["status"] == "failed"


async def test_deadline_fails_a_slow_run(env: Env) -> None:
    env.deps.settings.deadline_seconds = 0.3
    env.agent.delay = 1.0
    client = env.client()
    _, run_id = await ask(client)
    assert final(await stream(client, run_id))["status"] == "failed"


# Replay, reconnect and no double execution


async def test_reconnect_replays_identical_events_without_running_the_agent_again(
    env: Env,
) -> None:
    client = env.client()
    _, run_id = await ask(client)
    first = await stream(client, run_id)
    second = await stream(client, run_id)
    assert second == first and len(env.agent.calls) == 1
    assert await status_of(env, run_id) == ("succeeded", 1)


async def test_last_event_id_resumes_after_that_event(env: Env) -> None:
    client = env.client()
    _, run_id = await ask(client)
    first = await stream(client, run_id)
    resumed = await stream(client, run_id, **{"Last-Event-ID": "1"})
    assert resumed == first[2:]
    assert await stream(client, run_id, **{"Last-Event-ID": "garbage"}) == first
    assert await stream(client, run_id, **{"Last-Event-ID": str(len(first) - 1)}) == []


async def test_simultaneous_streams_execute_once_and_both_get_the_outcome(
    env: Env,
) -> None:
    env.agent.delay = 0.15
    client = env.client()
    _, run_id = await ask(client)
    a, b = await asyncio.gather(
        client.get(f"/v1/runs/{run_id}/events"), client.get(f"/v1/runs/{run_id}/events")
    )
    events_a, events_b = parse_sse(a.text), parse_sse(b.text)
    assert len(env.agent.calls) == 1
    assert final(events_a)["status"] == final(events_b)["status"] == "succeeded"
    assert events_a == events_b
    assert await status_of(env, run_id) == ("succeeded", 1)


async def test_many_simultaneous_streams_still_execute_once(env: Env) -> None:
    env.agent.delay = 0.05
    client = env.client()
    _, run_id = await ask(client)
    responses = await asyncio.gather(
        *(client.get(f"/v1/runs/{run_id}/events") for _ in range(8))
    )
    assert len(env.agent.calls) == 1
    assert {final(parse_sse(r.text))["status"] for r in responses} == {"succeeded"}


async def test_expired_lease_is_claimed_again_and_old_evidence_is_deleted(
    env: Env,
) -> None:
    client = env.client()
    _, run_id = await ask(client)
    claim = await env.store.claim(UUID(run_id))  # a worker that then dies
    assert claim is not None
    await env.deps.evidence.record(claim.run.run_id, claim.lease_token, [3])
    await env.sql("UPDATE app.runs SET lease_expires_at = now() - interval '1 second'")
    out = await stream(client, run_id)
    assert final(out)["status"] == "succeeded"
    assert await status_of(env, run_id) == ("succeeded", 2)
    assert {
        r[0] for r in await env.sql("SELECT passage_id FROM app.evidence_refs")
    } == {1, 2}


async def test_expired_lease_with_no_attempts_left_fails_the_run(env: Env) -> None:
    client = env.client()
    _, run_id = await ask(client)
    for _ in range(2):
        assert await env.store.claim(UUID(run_id)) is not None
        await env.sql(
            "UPDATE app.runs SET lease_expires_at = now() - interval '1 second'"
        )
    out = await stream(client, run_id)
    assert final(out)["status"] == "failed" and env.agent.calls == []
    assert await status_of(env, run_id) == ("failed", 2)


async def test_a_live_lease_held_by_someone_else_is_waited_for_not_stolen(
    env: Env,
) -> None:
    client = env.client()
    _, run_id = await ask(client)
    claim = await env.store.claim(UUID(run_id))
    assert claim is not None

    async def finish_later() -> None:
        await asyncio.sleep(0.3)
        from core.contracts import ResearchResult, RunStatus

        await env.store.update_status(
            claim.run.run_id, claim.lease_token,
            ResearchResult(run_id=claim.run.run_id, status=RunStatus.FAILED),
        )  # fmt: skip

    finisher = asyncio.create_task(finish_later())
    out = await stream(client, run_id)
    await finisher
    assert final(out)["status"] == "failed" and env.agent.calls == []


async def test_lease_lost_mid_run_sends_error_and_leaves_the_status_alone(
    env: Env,
) -> None:
    env.agent.delay = 0.3
    client = env.client()
    _, run_id = await ask(client)

    async def steal() -> None:
        await asyncio.sleep(0.45)
        await env.sql("UPDATE app.runs SET lease_token = gen_random_uuid()")

    thief = asyncio.create_task(steal())
    out = await stream(client, run_id)
    await thief
    assert out[-1]["event"] == "error" and out[-1]["data"]["result"] is None
    assert (await status_of(env, run_id))[0] == "running"
    assert await env.sql("SELECT 1 FROM app.messages WHERE role = 'assistant'") == []


async def test_a_missing_lease_cannot_save_an_answer(env: Env) -> None:
    from uuid import uuid4

    from core.contracts import ResearchResult, RunStatus
    from core.errors import LeaseLostError

    client = env.client()
    _, run_id = await ask(client)
    claim = await env.store.claim(UUID(run_id))
    assert claim is not None
    with pytest.raises(LeaseLostError):
        await env.store.update_status(
            claim.run.run_id,
            uuid4(),
            ResearchResult(run_id=claim.run.run_id, status=RunStatus.FAILED),
        )
    with pytest.raises(LeaseLostError):
        await env.store.add_usage(claim.run.run_id, uuid4(), 1, Decimal(1))
    with pytest.raises(LeaseLostError):
        await env.deps.evidence.record(claim.run.run_id, uuid4(), [1])


# Misc endpoints


async def test_health_and_readiness(env: Env) -> None:
    client = env.client(None)
    assert (await client.get("/healthz")).status_code == 200
    assert (await client.get("/readyz")).status_code == 200

    async def down() -> bool:
        return False

    env.deps.ready = down
    assert (await client.get("/readyz")).status_code == 503


async def test_history_shows_every_message_but_the_agent_gets_only_released_ones(
    env: Env,
) -> None:
    client = env.client()
    session_id = await new_session(client)
    ok = (await post_message(client, session_id, key="key-00001")).json()["run_id"]
    await stream(client, ok)
    env.agent.events = [retrieved(1), result(citations=[(999, "x")])]
    bad = (
        await post_message(client, session_id, content="second", key="key-00002")
    ).json()["run_id"]
    await stream(client, bad)
    blocked = (
        await post_message(
            client, session_id, content=f"x {FLAG_MARKER}", key="key-00003"
        )
    ).json()
    assert blocked["status"] == "blocked"
    history = (await client.get(f"/v1/sessions/{session_id}")).json()
    assert [m["role"] for m in history["messages"]] == [
        "user",
        "assistant",
        "user",
        "user",
    ]
    ctx = await env.deps.sessions.load_agent_context(UUID(session_id), "alice")
    assert (
        ctx is not None
        and next(m.content for m in ctx.messages) == "What did semaglutide do?"
    )
    assert len(ctx.messages) == 2


async def test_baseline_mode_is_passed_to_the_agent_service(env: Env) -> None:
    client = env.client()
    _, run_id = await ask(client, mode="baseline")
    assert final(await stream(client, run_id))["status"] == "succeeded"
    assert env.agent.calls[0]["mode"] == "baseline"
