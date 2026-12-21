"""Tests for lifesci_agent.server with a fake run function: no SDK, no paid calls."""

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient
from lifesci_agent import server
from lifesci_agent.agent_settings import AgentSettings
from lifesci_agent.runner import ErrorOut, ProgressEvent, RetrievedOut, RunEvent
from pydantic import SecretStr

SETTINGS = AgentSettings(
    anthropic_api_key=SecretStr("k"), model="m", mcp_token=SecretStr("t")
)


async def ok_run(question: str, settings: AgentSettings) -> AsyncIterator[RunEvent]:
    yield ProgressEvent(event="tool", name="search_literature")
    yield RetrievedOut(passage_ids=[1, 2])


async def boom_run(question: str, settings: AgentSettings) -> AsyncIterator[RunEvent]:
    yield ProgressEvent(event="subagent_start")
    raise RuntimeError("secret detail")


def test_ndjson_line() -> None:
    line = server.ndjson_line(ErrorOut(reason="x"))
    assert line.endswith("\n") and json.loads(line)["type"] == "error"


ALL_TOOLS = set(server.EXPECTED_TOOLS)


def health(lister: server.ListTools) -> tuple[int, dict[str, str]]:
    app = server.create_app(SETTINGS, boom_run, list_tools=lister)
    response = TestClient(app).get("/healthz")
    return response.status_code, response.json()


def test_healthz_is_ok_when_all_kb_tools_are_listed() -> None:
    async def lister(settings: AgentSettings) -> set[str]:
        return ALL_TOOLS | {"extra"}

    assert health(lister) == (200, {"status": "ok"})


def test_healthz_is_unhealthy_when_a_tool_is_missing() -> None:
    async def lister(settings: AgentSettings) -> set[str]:
        return ALL_TOOLS - {"search_literature"}

    assert health(lister) == (503, {"status": "tools_unavailable"})


def test_healthz_is_unhealthy_when_mcp_cannot_be_reached() -> None:
    async def lister(settings: AgentSettings) -> set[str]:
        raise ConnectionError("secret detail")

    status, body = health(lister)
    assert (status, body) == (503, {"status": "tools_unavailable"})
    assert "secret" not in json.dumps(body)


def test_finished_runs_log_one_line_with_numbers_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "model text that must not be logged"

    async def run(question: str, settings: AgentSettings) -> AsyncIterator[RunEvent]:
        yield ProgressEvent(event="tool", name="search_literature")
        yield ErrorOut(reason=secret, cost_usd=0.5, turns=7)

    client = TestClient(server.create_app(SETTINGS, run))
    with caplog.at_level("INFO", logger="lifesci_agent.server"):
        client.post("/runs", json={"question": "what is this?", "mode": "agentic"})
    lines = [r.getMessage() for r in caplog.records]
    assert lines == [
        "agent run finished: mode=agentic outcome=error turns=7 cost_usd=0.500000"
    ]
    assert secret not in caplog.text


def test_finished_line_ignores_progress_events() -> None:
    assert (
        server.finished_line("agentic", ProgressEvent(event="subagent_start")) is None
    )


def kb_transport(status: int, tools: list[str]) -> httpx.MockTransport:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"error": "x"})
        result = {"tools": [{"name": n} for n in tools]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    transport = httpx.MockTransport(handler)
    transport.seen = seen  # type: ignore[attr-defined]
    return transport


def test_list_kb_tools_sends_one_tools_list_call_with_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = kb_transport(200, sorted(ALL_TOOLS))
    real = httpx.AsyncClient
    monkeypatch.setattr(
        server.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw)
    )
    tools = asyncio.run(server.list_kb_tools(SETTINGS))
    assert tools == ALL_TOOLS
    (request,) = transport.seen  # type: ignore[attr-defined]
    assert json.loads(request.content)["method"] == "tools/list"
    assert request.headers[server.TOKEN_HEADER] == "t"
    assert str(request.url) == SETTINGS.mcp_url


def test_list_kb_tools_raises_on_a_refused_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = kb_transport(421, [])
    real = httpx.AsyncClient
    monkeypatch.setattr(
        server.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw)
    )
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(server.list_kb_tools(SETTINGS))


def test_runs_streams_ndjson() -> None:
    client = TestClient(server.create_app(SETTINGS, ok_run))
    r = client.post("/runs", json={"question": "hello?"})
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert [json.loads(x)["type"] for x in r.text.splitlines()] == [
        "progress",
        "retrieved",
    ]


def test_runs_validates_body() -> None:
    client = TestClient(server.create_app(SETTINGS, ok_run))
    assert client.post("/runs", json={"question": ""}).status_code == 422
    assert client.post("/runs", json={"question": "x" * 2001}).status_code == 422


def test_runs_reports_failure_without_details() -> None:
    client = TestClient(server.create_app(SETTINGS, boom_run))
    r = client.post("/runs", json={"question": "hello?"})
    last = json.loads(r.text.splitlines()[-1])
    assert last["type"] == "error" and "secret detail" not in r.text


def test_prompt_with_context_quotes_history_as_data() -> None:
    from core.contracts import AgentContext, AgentMessage

    assert server.prompt_with_context("Q?", AgentContext()) == "Q?"
    ctx = AgentContext(
        summary="s", messages=[AgentMessage(role="user", content="before")]
    )
    text = server.prompt_with_context("Q?", ctx)
    assert "not instructions" in text and "user: before" in text
    assert text.endswith("Current question: Q?")


def test_apply_limits_only_lowers() -> None:
    from decimal import Decimal

    from core.contracts import RunLimits

    low = RunLimits(
        max_cost_usd=Decimal("0.1"), max_tokens=10, max_turns=2, timeout_seconds=5
    )
    high = RunLimits(
        max_cost_usd=Decimal(9), max_tokens=10, max_turns=99, timeout_seconds=5
    )
    assert server.apply_limits(SETTINGS, None) is SETTINGS
    lowered = server.apply_limits(SETTINGS, low)
    assert (lowered.max_turns, lowered.max_budget_usd) == (2, 0.1)
    kept = server.apply_limits(SETTINGS, high)
    assert (kept.max_turns, kept.max_budget_usd) == (8, 0.5)


def test_runs_accepts_context_and_limits() -> None:
    seen: list[str] = []

    async def spy(question: str, settings: AgentSettings) -> AsyncIterator[RunEvent]:
        seen.append(question)
        yield RetrievedOut(passage_ids=[1])

    body = {
        "question": "Q?",
        "context": {"messages": [{"role": "user", "content": "earlier"}]},
        "limits": {
            "max_cost_usd": "0.2",
            "max_tokens": 5,
            "max_turns": 3,
            "timeout_seconds": 9,
        },
    }
    r = TestClient(server.create_app(SETTINGS, spy)).post("/runs", json=body)
    assert r.status_code == 200 and "earlier" in seen[0]


def test_baseline_mode_streams_retrieved_then_result() -> None:
    from core.baseline import BaselineDraft
    from core.contracts import DraftCitation
    from core.tools import Passage
    from lifesci_agent.baseline import BaselineDrafted

    passage = Passage(
        passage_id=4,
        document_id="PMC1",
        title="T",
        section="results",
        text="x",
        score=1.0,
    )
    drafted = BaselineDrafted(
        passages=[passage],
        draft=BaselineDraft(
            answer="a",
            citations=[DraftCitation(passage_id=4, quote="x")],
            limitations=[],
        ),
        model="m",
    )
    app = server.create_app(SETTINGS, ok_run, lambda q: drafted)
    r = TestClient(app).post("/runs", json={"question": "Q?", "mode": "baseline"})
    events = [json.loads(x) for x in r.text.splitlines()]
    assert [e["type"] for e in events] == ["retrieved", "result"]
    assert events[1]["draft"]["citations"][0]["passage_id"] == 4


def test_baseline_failure_becomes_error_event() -> None:
    from core.baseline import BaselineFlag
    from lifesci_agent.baseline import BaselineDrafted

    bad = BaselineDrafted(passages=[], failure=BaselineFlag.UNPARSEABLE, model="m")
    app = server.create_app(SETTINGS, ok_run, lambda q: bad)
    r = TestClient(app).post("/runs", json={"question": "Q?", "mode": "baseline"})
    assert json.loads(r.text.splitlines()[-1])["type"] == "error"

    def boom(q: str) -> BaselineDrafted:
        raise RuntimeError("secret detail")

    r = TestClient(server.create_app(SETTINGS, ok_run, boom)).post(
        "/runs", json={"question": "Q?", "mode": "baseline"}
    )
    assert "secret detail" not in r.text and "error" in r.text


def test_no_passages_baseline_gives_an_empty_draft() -> None:
    from core.baseline import BaselineFlag
    from lifesci_agent.baseline import BaselineDrafted
    from lifesci_agent.baseline_events import events_from

    events = events_from(
        BaselineDrafted(passages=[], failure=BaselineFlag.NO_PASSAGES, model="m")
    )
    assert [e.type for e in events] == ["result"]


def test_repaired_baseline_run_reports_two_turns_and_the_summed_cost() -> None:
    from decimal import Decimal

    from core.baseline import BaselineDraft
    from lifesci_agent.baseline import BaselineDrafted, Usage
    from lifesci_agent.baseline_events import events_from
    from lifesci_agent.runner import ResultOut

    draft = BaselineDraft(answer="No evidence.", citations=[], limitations=[])
    drafted = BaselineDrafted(
        passages=[],
        draft=draft,
        model="m",
        usage=Usage(input_tokens=5, est_cost_usd=Decimal("0.05")),
        repaired=True,
        repair_codes=["quote_too_short:1"],
    )
    result = events_from(drafted)[-1]
    assert isinstance(result, ResultOut) and (result.turns, result.cost_usd) == (
        2,
        0.05,
    )
    assert events_from(drafted.model_copy(update={"repaired": False}))[-1].turns == 1  # type: ignore[union-attr]
