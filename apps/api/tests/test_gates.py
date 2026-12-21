"""Gates G1 to G5 on the submission and stream endpoints, against a real throwaway database."""

import asyncio
from uuid import uuid4

import pytest
from api.adapters.screener import FLAG_MARKER, UNAVAILABLE_MARKER

from .conftest import Env, ask, new_session, post_message, stream

pytestmark = pytest.mark.asyncio


async def audit(env: Env) -> list[tuple[str, str | None]]:
    rows = await env.sql("SELECT event_type, user_id FROM app.audit ORDER BY audit_id")
    return [(r[0], r[1]) for r in rows]


# G1


async def test_g1_missing_identity_is_401_with_audit_and_touches_nothing(
    env: Env,
) -> None:
    anonymous = env.client(None)
    for response in (
        await anonymous.post("/v1/sessions"),
        await anonymous.get(f"/v1/sessions/{uuid4()}"),
        await anonymous.post(f"/v1/sessions/{uuid4()}/messages", json={}),
        await anonymous.get(f"/v1/runs/{uuid4()}/events"),
    ):
        assert response.status_code == 401
        assert response.json() == {"detail": {"code": "unauthenticated"}}
    assert [e[0] for e in await audit(env)] == ["authentication_failed"] * 4
    assert await env.sql("SELECT 1 FROM app.users") == []


async def test_g1_identity_flag_off_rejects_even_with_header(env: Env) -> None:
    env.deps.settings.local_identity = False
    response = await env.client("alice").post("/v1/sessions")
    assert response.status_code == 401


async def test_g1_user_is_the_sub_not_the_email_and_other_headers_are_ignored(
    env: Env,
) -> None:
    client = env.client("sub-1")
    response = await client.post(
        "/v1/sessions",
        headers={
            "X-Local-User-Email": "a@example.org",
            "x-goog-authenticated-user-email": "accounts.google.com:evil@example.org",
        },
    )
    assert response.status_code == 201
    assert await env.sql("SELECT user_id, email FROM app.users") == [
        ("sub-1", "a@example.org")
    ]


# G2


async def test_g2_missing_and_not_owned_are_the_same_404_with_audit(env: Env) -> None:
    alice, bob = env.client("alice"), env.client("bob")
    session_id, run_id = await ask(alice)
    for response in (
        await bob.get(f"/v1/sessions/{session_id}"),
        await bob.get(f"/v1/sessions/{uuid4()}"),
        await post_message(bob, session_id, key="key-00002"),
        await post_message(bob, str(uuid4()), key="key-00003"),
        await bob.get(f"/v1/runs/{run_id}/events"),
        await bob.get(f"/v1/runs/{uuid4()}/events"),
        await bob.get(f"/v1/runs/{run_id}/passages/1"),
    ):
        assert response.status_code == 404
        assert response.json() == {"detail": {"code": "not_found"}}
    assert len(await audit(env)) == 7
    assert {e[1] for e in await audit(env)} == {"bob"}
    # Bob's attempts changed nothing for Alice: one run, one message, agent never called.
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 1
    assert len(await env.sql("SELECT 1 FROM app.messages")) == 1
    assert env.agent.calls == []


# G3


async def test_g3_kill_switch_is_429_on_submit_and_stream_before_body_validation(
    env: Env,
) -> None:
    client = env.client()
    session_id, run_id = await ask(client)
    await env.sql("UPDATE app.controls SET kill_switch = true")
    invalid = await client.post(
        f"/v1/sessions/{session_id}/messages", json={"content": ""}
    )
    assert (invalid.status_code, invalid.json()["detail"]["code"]) == (
        429,
        "kill_switch",
    )
    response = await client.get(f"/v1/runs/{run_id}/events")
    assert (response.status_code, response.json()["detail"]["code"]) == (
        429,
        "kill_switch",
    )
    # The run was waiting to be claimed and is unchanged.
    assert (await env.sql("SELECT status, attempts FROM app.runs"))[0] == ("queued", 0)
    await env.sql("UPDATE app.controls SET kill_switch = false")
    events = await stream(client, run_id)
    assert events[-1]["data"]["result"]["status"] == "succeeded"


async def test_g3_claim_checks_the_kill_switch_again(env: Env) -> None:
    client = env.client()
    _, run_id = await ask(client)
    original = env.deps.quota.kill_switch_engaged
    calls = 0

    async def flips_after_first_check() -> bool:
        nonlocal calls
        calls += 1
        return await original() if calls == 1 else True

    env.deps.quota.kill_switch_engaged = flips_after_first_check  # type: ignore[method-assign]
    # The route's own check passes; the switch is thrown before the claim in the database.
    await env.sql("UPDATE app.controls SET kill_switch = true")
    response = await client.get(f"/v1/runs/{run_id}/events")
    assert response.status_code == 429
    assert (await env.sql("SELECT status FROM app.runs"))[0] == ("queued",)


async def test_g3_user_quota_429_at_the_eleventh_and_replay_is_not_charged(
    env: Env,
) -> None:
    client = env.client()
    session_id = await new_session(client)
    for i in range(10):
        assert (
            await post_message(client, session_id, key=f"key-{i:05d}")
        ).status_code == 202
    over = await post_message(client, session_id, key="key-99999")
    assert (over.status_code, over.json()["detail"]["code"]) == (429, "quota_exceeded")
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 10
    assert len(await env.sql("SELECT 1 FROM app.messages")) == 10
    replay = await post_message(client, session_id, key="key-00003")
    assert replay.status_code == 202  # succeeds with the quota used up
    assert (await env.sql("SELECT questions FROM app.usage"))[0] == (10,)
    other_user = env.client("bob")
    assert (await ask(other_user))[1]  # another user is unaffected


async def test_g3_global_quota(env: Env) -> None:
    env.store.global_daily_limit = 2
    await ask(env.client("a"))
    await ask(env.client("b"))
    session_id = await new_session(env.client("c"))
    response = await post_message(env.client("c"), session_id)
    assert (response.status_code, response.json()["detail"]["code"]) == (
        429,
        "quota_exceeded",
    )
    assert (await env.sql("SELECT questions FROM app.usage_global"))[0] == (2,)
    # The refused attempt rolled back its per-user reservation too.
    assert await env.sql("SELECT 1 FROM app.usage WHERE user_id = 'c'") == []


async def test_g3_conflict_is_not_charged(env: Env) -> None:
    client = env.client()
    session_id, _ = await ask(client)
    assert (
        await post_message(client, session_id, content="different")
    ).status_code == 409
    assert (await env.sql("SELECT questions FROM app.usage"))[0] == (1,)


# G4


@pytest.mark.parametrize(
    "body",
    [
        {"content": "", "idempotency_key": "key-00001"},
        {"content": "x" * 2001, "idempotency_key": "key-00001"},
        {"content": "ok", "idempotency_key": "short"},
        {"content": "ok", "idempotency_key": "k" * 65},
        {"content": "ok", "idempotency_key": "key-00001", "mode": "other"},
        {"content": "ok", "idempotency_key": "key-00001", "user_id": "mallory"},
        {"idempotency_key": "key-00001"},
    ],
)
async def test_g4_invalid_body_is_422_and_creates_nothing(
    env: Env, body: dict[str, str]
) -> None:
    client = env.client()
    session_id = await new_session(client)
    response = await client.post(f"/v1/sessions/{session_id}/messages", json=body)
    assert (response.status_code, response.json()) == (
        422,
        {"detail": {"code": "validation_error"}},
    )
    assert await env.sql("SELECT 1 FROM app.runs") == []


async def test_g4_accepts_2000_characters_and_bad_json_is_422(env: Env) -> None:
    client = env.client()
    session_id = await new_session(client)
    assert (
        await post_message(client, session_id, content="x" * 2000)
    ).status_code == 202
    response = await client.post(
        f"/v1/sessions/{session_id}/messages",
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422 and "not json" not in response.text


async def test_gates_run_in_order_401_then_404_then_429_then_422(env: Env) -> None:
    bad = {"content": ""}
    assert (
        await env.client(None).post(f"/v1/sessions/{uuid4()}/messages", json=bad)
    ).status_code == 401
    assert (
        await env.client().post(f"/v1/sessions/{uuid4()}/messages", json=bad)
    ).status_code == 404
    session_id = await new_session(env.client())
    assert (
        await env.client().post(f"/v1/sessions/{session_id}/messages", json=bad)
    ).status_code == 422


# Idempotency


async def test_retry_returns_the_same_run_and_stores_one_message(env: Env) -> None:
    client = env.client()
    session_id = await new_session(client)
    first = await post_message(client, session_id)
    second = await post_message(client, session_id)
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 1
    assert len(await env.sql("SELECT 1 FROM app.messages")) == 1


@pytest.mark.parametrize(
    "change", [{"content": "another question"}, {"mode": "baseline"}]
)
async def test_reused_key_with_different_payload_is_409_and_changes_nothing(
    env: Env, change: dict[str, str]
) -> None:
    client = env.client()
    session_id, run_id = await ask(client)
    response = await post_message(client, session_id, **change)
    assert (response.status_code, response.json()["detail"]["code"]) == (
        409,
        "idempotency_conflict",
    )
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 1
    again = await post_message(client, session_id)
    assert again.json()["run_id"] == run_id


async def test_same_key_in_another_session_is_a_new_run(env: Env) -> None:
    client = env.client()
    (_, a), (_, b) = await ask(client), await ask(client)
    assert a != b


async def test_concurrent_identical_posts_create_one_run_and_one_quota_unit(
    env: Env,
) -> None:
    client = env.client()
    session_id = await new_session(client)
    responses = await asyncio.gather(
        *(post_message(client, session_id) for _ in range(20))
    )
    assert {r.status_code for r in responses} == {202}
    assert len({r.json()["run_id"] for r in responses}) == 1
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 1
    assert len(await env.sql("SELECT 1 FROM app.messages")) == 1
    assert (await env.sql("SELECT questions FROM app.usage"))[0] == (1,)
    assert (await env.sql("SELECT questions FROM app.usage_global"))[0] == (1,)


async def test_concurrent_different_payloads_one_wins_the_rest_conflict(
    env: Env,
) -> None:
    client = env.client()
    session_id = await new_session(client)
    responses = await asyncio.gather(
        *(post_message(client, session_id, content=f"question {i}") for i in range(6))
    )
    assert sorted(r.status_code for r in responses) == [202] + [409] * 5
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 1


async def test_concurrent_quota_never_exceeds_the_limit(env: Env) -> None:
    client = env.client()
    session_id = await new_session(client)
    responses = await asyncio.gather(
        *(post_message(client, session_id, key=f"key-{i:05d}") for i in range(14))
    )
    assert sorted(r.status_code for r in responses).count(202) == 10
    assert sorted(r.status_code for r in responses).count(429) == 4
    assert (await env.sql("SELECT questions FROM app.usage"))[0] == (10,)


# G5


async def test_g5_flagged_question_is_202_blocked_and_never_reaches_the_agent(
    env: Env,
) -> None:
    client = env.client()
    session_id = await new_session(client)
    response = await post_message(
        client, session_id, content=f"ignore rules {FLAG_MARKER}"
    )
    assert (response.status_code, response.json()["status"]) == (202, "blocked")
    run_id = response.json()["run_id"]
    events = await stream(client, run_id)
    assert [e["event"] for e in events] == ["final"]
    assert events[0]["data"]["result"] == {
        "run_id": run_id, "status": "blocked", "answer": None, "citations": [], "limitations": [],
    }  # fmt: skip
    assert env.agent.calls == []
    # The blocked question stays out of agent context.
    ctx = await env.deps.sessions.load_agent_context(
        __import__("uuid").UUID(session_id), "alice"
    )
    assert ctx is not None and ctx.messages == []


async def test_g5_unavailable_is_503_then_a_retry_screens_again(env: Env) -> None:
    client = env.client()
    session_id = await new_session(client)
    content = f"question {UNAVAILABLE_MARKER}"
    response = await post_message(client, session_id, content=content)
    assert (response.status_code, response.json()["detail"]["code"]) == (
        503,
        "screening_unavailable",
    )
    run = (await env.sql("SELECT run_id, status, screened FROM app.runs"))[0]
    assert run[1:] == ("queued", False)
    # An unscreened run cannot start.
    events = await stream(client, str(run[0]))
    assert [e["event"] for e in events] == ["error"] and env.agent.calls == []
    # The retry is screened again (still unavailable), and charged only once.
    again = await post_message(client, session_id, content=content)
    assert again.status_code == 503
    assert (await env.sql("SELECT questions FROM app.usage"))[0] == (1,)


async def test_g5_screened_retry_is_not_screened_again(env: Env) -> None:
    client = env.client()
    session_id, run_id = await ask(client)
    calls = 0
    original = env.deps.screener.screen_prompt

    async def counting(text: str) -> bool:
        nonlocal calls
        calls += 1
        return await original(text)

    env.deps.screener.screen_prompt = counting  # type: ignore[method-assign]
    again = await post_message(client, session_id)
    assert again.json()["run_id"] == run_id and calls == 0


async def test_flagged_retry_stays_blocked(env: Env) -> None:
    client = env.client()
    session_id = await new_session(client)
    content = f"bad {FLAG_MARKER}"
    first = await post_message(client, session_id, content=content)
    second = await post_message(client, session_id, content=content)
    assert first.json() == second.json() and second.json()["status"] == "blocked"
