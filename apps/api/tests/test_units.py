"""Unit tests for pure functions and small adapters: no database."""

import asyncio
import json
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from api.adapters.agent_http import (
    AgentRunError,
    HttpAgentOrchestrator,
    map_line,
    tokens_of,
)
from api.adapters.postgres import content_hash
from api.adapters.screener import FLAG_MARKER, UNAVAILABLE_MARKER, LocalStubScreener
from api.errors import ApiError
from api.events import parse_last_event_id, sse_item
from api.identity import local_identity
from api.service import parse_message
from api.settings import Settings, load_settings
from core.contracts import (
    AgentContext,
    DraftResult,
    RetrievedEvent,
    RunEvent,
    RunLimits,
    Stage,
    StageEvent,
    ToolEvent,
    ToolName,
    UsageEvent,
)
from core.errors import ScreeningUnavailableError
from pydantic import SecretStr, ValidationError


def test_settings_refuse_the_test_identity_on_cloud_run() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=SecretStr("x"), local_identity=True, on_cloud_run=True)
    Settings(database_url=SecretStr("x"), local_identity=False, on_cloud_run=True)
    Settings(database_url=SecretStr("x"), local_identity=True, on_cloud_run=False)


def test_timing_defaults_and_lease_must_outlast_deadline() -> None:
    s = Settings(database_url=SecretStr("x"))
    assert (s.deadline_seconds, s.lease_seconds, s.limits.timeout_seconds) == (
        120,
        150,
        120,
    )
    assert s.tail_max_seconds > s.lease_seconds
    with pytest.raises(ValueError, match="lease_seconds"):
        Settings(database_url=SecretStr("x"), deadline_seconds=100, lease_seconds=100)


def test_load_settings_reads_the_environment() -> None:
    env = {
        "DATABASE_URL": "postgresql://u@h/d",
        "API_LOCAL_IDENTITY": "1",
        "AGENT_URL": "http://a:1",
    }
    s = load_settings(env)
    assert (s.local_identity, s.on_cloud_run, s.agent_url) == (
        True,
        False,
        "http://a:1",
    )
    assert "postgresql" not in repr(s)  # the secret is masked
    with pytest.raises(ValidationError):
        load_settings(env | {"K_SERVICE": "api"})
    with pytest.raises(RuntimeError):
        load_settings({})
    assert load_settings({"DATABASE_URL": "x"}).local_identity is False


def test_daily_quotas_default_to_10_and_100_and_can_be_set_by_environment() -> None:
    default = load_settings({"DATABASE_URL": "x"})
    assert (default.user_daily_limit, default.global_daily_limit) == (10, 100)
    blank = load_settings(
        {"DATABASE_URL": "x", "API_USER_DAILY_LIMIT": " ", "API_GLOBAL_DAILY_LIMIT": ""}
    )
    assert (blank.user_daily_limit, blank.global_daily_limit) == (10, 100)
    env = {
        "DATABASE_URL": "x",
        "API_USER_DAILY_LIMIT": "50",
        "API_GLOBAL_DAILY_LIMIT": "200",
    }
    s = load_settings(env)
    assert (s.user_daily_limit, s.global_daily_limit) == (50, 200)
    with pytest.raises(ValidationError):
        load_settings(env | {"API_USER_DAILY_LIMIT": "0"})
    with pytest.raises(ValueError):
        load_settings(env | {"API_GLOBAL_DAILY_LIMIT": "many"})


def test_local_identity_uses_sub_and_never_email() -> None:
    user = local_identity(" sub-1 ", "a@b.c")
    assert user is not None and (user.user_id, user.email) == ("sub-1", "a@b.c")
    assert local_identity("s", None) is not None
    assert local_identity(None, "a@b.c") is None
    assert local_identity("  ", "a@b.c") is None
    assert local_identity("x" * 256, None) is None


def test_stub_screener_fails_closed() -> None:
    screener = LocalStubScreener()
    assert asyncio.run(screener.screen_prompt("fine")) is True
    assert asyncio.run(screener.screen_response(f"a {FLAG_MARKER}")) is False
    with pytest.raises(ScreeningUnavailableError):
        asyncio.run(screener.screen_prompt(UNAVAILABLE_MARKER))
    with pytest.raises(ScreeningUnavailableError):
        asyncio.run(screener.screen_response(f"{FLAG_MARKER} {UNAVAILABLE_MARKER}"))


def test_parse_message_error_never_echoes_input() -> None:
    ok = parse_message(b'{"content": "hi", "idempotency_key": "key-00001"}')
    assert (ok.mode, ok.content) == ("agentic", "hi")
    for raw in (
        b"{oops secret",
        b'{"content": "", "idempotency_key": "key-00001"}',
        b"[]",
    ):
        with pytest.raises(ApiError) as caught:
            parse_message(raw)
        assert (caught.value.status_code, caught.value.code) == (
            422,
            "validation_error",
        )
        assert "secret" not in str(caught.value)


def test_content_hash_is_sha256_of_utf8() -> None:
    assert len(content_hash("é")) == 64 and content_hash("é") != content_hash("e")
    assert (
        content_hash("a")
        == "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb"
    )


def test_sse_item_and_last_event_id() -> None:
    event = RunEvent(run_id=uuid4(), seq=3, type="stage", stage=Stage.SEARCHING)
    item = sse_item(event)
    assert (item["event"], item["id"]) == ("stage", "3")
    assert json.loads(item["data"])["stage"] == "searching"
    assert [parse_last_event_id(v) for v in (None, "4", "x", "-2", "0")] == [
        -1,
        4,
        -1,
        -1,
        0,
    ]


def test_tokens_of_sums_every_kind() -> None:
    assert (
        tokens_of(
            {
                "input_tokens": 1,
                "output_tokens": 2,
                "cache_read_tokens": 3,
                "cache_write_tokens": 4,
            }
        )
        == 10
    )
    assert tokens_of({}) == 0


def test_map_line_progress_becomes_stage_and_tool_events() -> None:
    events, stage = map_line(
        {"type": "progress", "event": "tool", "name": "search_literature"},
        Stage.PLANNING,
    )
    assert events == [
        StageEvent(stage=Stage.SEARCHING),
        ToolEvent(tool=ToolName.SEARCH_LITERATURE, latency_ms=0),
    ]
    events, stage = map_line(
        {"type": "progress", "event": "tool", "name": "get_related_articles"}, stage
    )
    assert [type(e) for e in events] == [ToolEvent]  # same stage: no new stage event
    events, stage = map_line(
        {"type": "progress", "event": "tool", "name": "validate_citation"}, stage
    )
    assert events[0] == StageEvent(stage=Stage.REVIEWING)


def test_map_line_drops_unknown_tools_and_subagent_markers() -> None:
    for obj in (
        {"type": "progress", "event": "tool", "name": "rm -rf"},
        {"type": "progress", "event": "subagent_start"},
    ):
        assert map_line(obj, None) == ([], None)


def test_map_line_retrieved_result_and_errors() -> None:
    events, _ = map_line({"type": "retrieved", "passage_ids": [1, 2]}, None)
    assert events == [RetrievedEvent(passage_ids=[1, 2])]
    result = {
        "type": "result", "cost_usd": 0.25, "usage": {"input_tokens": 5},
        "draft": {"answer": "a", "citations": [{"passage_id": 1, "quote": "q"}], "limitations": []},
    }  # fmt: skip
    events, stage = map_line(result, Stage.SEARCHING)
    assert events[0] == UsageEvent(tokens=5, est_cost_usd=Decimal("0.25"))
    assert events[1] == StageEvent(stage=Stage.DRAFTING)
    assert isinstance(events[2], DraftResult) and stage is Stage.DRAFTING
    with pytest.raises(AgentRunError):
        map_line({"type": "error", "reason": "x"}, None)
    with pytest.raises(AgentRunError):
        map_line({"type": "other"}, None)
    timed, _ = map_line(
        {
            "type": "progress",
            "event": "tool",
            "name": "search_literature",
            "latency_ms": 1234,
        },
        Stage.SEARCHING,
    )
    assert timed == [ToolEvent(tool=ToolName.SEARCH_LITERATURE, latency_ms=1234)]
    for bad in (None, -5, "slow", True):
        untimed, _ = map_line(
            {
                "type": "progress",
                "event": "tool",
                "name": "search_literature",
                "latency_ms": bad,
            },
            Stage.SEARCHING,
        )
        assert untimed == [ToolEvent(tool=ToolName.SEARCH_LITERATURE, latency_ms=0)]
    # a short reason code is carried into the error (for the log); free text is not
    with pytest.raises(AgentRunError, match="tools_unavailable$"):
        map_line({"type": "error", "reason": "tools_unavailable"}, None)
    with pytest.raises(AgentRunError) as free_text:
        map_line({"type": "error", "reason": "Run ended: secret text here"}, None)
    assert str(free_text.value) == "agent reported an error"
    with pytest.raises(ValidationError):
        map_line({"type": "retrieved", "passage_ids": []}, None)


LIMITS = RunLimits(
    max_cost_usd=Decimal(1), max_tokens=10, max_turns=2, timeout_seconds=5
)


async def collect(lines: list[str], status: int = 200) -> list[object]:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["question"] == "Q?" and body["limits"]["max_turns"] == 2
        return httpx.Response(status, content="\n".join(lines).encode())

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://agent"
    )
    return [
        e
        async for e in HttpAgentOrchestrator(client).run(
            uuid4(), "agentic", "Q?", AgentContext(), LIMITS
        )
    ]


@pytest.mark.asyncio
async def test_orchestrator_stops_at_the_draft_and_starts_with_planning() -> None:
    draft = {"type": "result", "cost_usd": 0, "usage": {}, "draft": {"answer": "a"}}
    events = await collect(
        [json.dumps(draft), json.dumps({"type": "error", "reason": "late"})]
    )
    assert events[0] == StageEvent(stage=Stage.PLANNING) and isinstance(
        events[-1], DraftResult
    )


@pytest.mark.parametrize(
    "lines,status",
    [
        ([], 200),
        (["not json"], 200),
        (["[1]"], 200),
        (
            [
                json.dumps(
                    {"type": "progress", "event": "tool", "name": "search_literature"}
                )
            ],
            200,
        ),
        (["{}"], 500),
    ],
)
@pytest.mark.asyncio
async def test_orchestrator_raises_agent_run_error(
    lines: list[str], status: int
) -> None:
    with pytest.raises(AgentRunError):
        await collect(lines, status)


@pytest.mark.asyncio
async def test_orchestrator_reports_the_cost_of_an_aborted_run() -> None:
    seen: list[object] = []

    def handler(_r: httpx.Request) -> httpx.Response:
        line = json.dumps({"type": "error", "reason": "x", "cost_usd": 0.4})
        return httpx.Response(200, content=line.encode())

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://agent"
    )
    agent = HttpAgentOrchestrator(client)
    with pytest.raises(AgentRunError):
        async for event in agent.run(uuid4(), "agentic", "Q?", AgentContext(), LIMITS):
            seen.append(event)
    assert seen[-1] == UsageEvent(tokens=0, est_cost_usd=Decimal("0.4"))


def test_g6_diagnosis_gives_codes_and_ids_but_no_text() -> None:
    from api.service import g6_diagnosis
    from core.contracts import CitablePassage, DraftCitation
    from pydantic import HttpUrl

    passage = CitablePassage(
        passage_id=1,
        document_id="PMC1",
        section="results",
        source_url=HttpUrl("https://e.org/1"),
        text="these are the real words of the passage as stored",
    )
    draft = DraftResult(
        answer="secret model text [P1] [P9]",
        citations=[
            DraftCitation(
                passage_id=1, quote="these are the real  words of the passage as stored"
            ),
            DraftCitation(
                passage_id=1, quote="this invented quote is not in the passage"
            ),
            DraftCitation(
                passage_id=9, quote="whatever the model wrote here at some length"
            ),
        ],
    )
    reasons = g6_diagnosis(draft, {1: passage})
    assert reasons == [
        "quote_not_in_passage:1",
        "passage_not_retrieved_or_not_indexed:9",
    ]
    minus = passage.model_copy(
        update={"text": "the mean change of \u221215.2% in body weight"}
    )
    assert (
        g6_diagnosis(
            DraftResult(
                answer="a [P1]",
                citations=[
                    DraftCitation(
                        passage_id=1, quote="the mean change of -15.2% in body weight"
                    )
                ],
            ),
            {1: minus},
        )
        == []
    )
    mismatch = DraftResult(
        answer="x [P1] [P5]",
        citations=[
            DraftCitation(
                passage_id=1, quote="these are the real words of the passage as stored"
            ),
            DraftCitation(
                passage_id=9, quote="these are the real words of the passage as stored"
            ),
        ],
    )
    assert g6_diagnosis(mismatch, {1: passage, 9: passage}) == [
        "tag_citation_mismatch:5",
        "tag_citation_mismatch:9",
    ]
    assert "invented" not in str(reasons) and g6_diagnosis(
        DraftResult(answer=" "), {}
    ) == ["empty_answer"]


def test_g6_diagnosis_names_quote_support_codes_and_ids_only() -> None:
    from api.service import g6_diagnosis
    from core.contracts import CitablePassage, DraftCitation
    from pydantic import HttpUrl

    text = "Body weight fell by 14.9% with semaglutide in the trial"
    passage = CitablePassage(
        passage_id=1,
        document_id="PMC1",
        section="results",
        source_url=HttpUrl("https://e.org/1"),
        text=text,
    )
    short = DraftResult(
        answer="secret text [P1]",
        citations=[DraftCitation(passage_id=1, quote="fell by")],
    )
    assert g6_diagnosis(short, {1: passage}) == ["quote_too_short:1"]
    wrong = DraftResult(
        answer="secret text 99.9% [P1]",
        citations=[DraftCitation(passage_id=1, quote=text)],
    )
    assert g6_diagnosis(wrong, {1: passage}) == ["number_not_in_quote:1"]
    right = DraftResult(
        answer="fell 14.9% [P1]", citations=[DraftCitation(passage_id=1, quote=text)]
    )
    assert g6_diagnosis(right, {1: passage}) == []
