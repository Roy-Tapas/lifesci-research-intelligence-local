"""Tests for lifesci_agent.runner. The SDK query is a fake generator: no paid calls."""

from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from core.contracts import RetrievedEvent
from lifesci_agent import runner
from lifesci_agent.agent_settings import AgentSettings
from pydantic import SecretStr

SETTINGS = AgentSettings(
    anthropic_api_key=SecretStr("sk-test-secret"),
    model="claude-sonnet-5-5",
    mcp_url="http://x/mcp",
    mcp_token=SecretStr("tok-secret"),
    max_turns=8,
    max_budget_usd=0.5,
)

DRAFT = {
    "answer": "Weight fell [P1].",
    "citations": [
        {"passage_id": 1, "quote": "weight fell in the treated group over time"}
    ],
    "limitations": [],
}


def result(structured: Any = DRAFT, is_error: bool = False) -> ResultMessage:
    return ResultMessage(
        subtype="success", duration_ms=1, duration_api_ms=1, is_error=is_error, num_turns=3,
        session_id="s", total_cost_usd=0.12, structured_output=structured,
        usage={"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 2},
    )  # fmt: skip


def fake_query(messages: list[Any], sink_ids: list[int] | None = None) -> Any:
    async def q(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        for m in messages:
            if (
                sink_ids
                and isinstance(m, AssistantMessage)
                and any(
                    getattr(b, "name", "").endswith("search_literature")
                    for b in m.content
                )
            ):
                # the PostToolUse hook would fill this; emulate with the real hook callback
                hook = options.hooks["PostToolUse"][0].hooks[0]
                resp = {"passages": [{"passage_id": i} for i in sink_ids]}
                await hook(
                    {
                        "tool_name": "mcp__kb__search_literature",
                        "tool_input": {},
                        "tool_response": resp,
                    },
                    None,
                    {},
                )
            yield m

    return q


def assistant(*names: str) -> AssistantMessage:
    return AssistantMessage(
        content=[ToolUseBlock(id=n, name=n, input={}) for n in names], model="m"
    )


@pytest.mark.asyncio
async def collect(q: Any) -> list[Any]:
    return [e async for e in runner.run_agent("question?", SETTINGS, sdk_query=q)]


def test_build_options_locks_down() -> None:
    sink: list[RetrievedEvent] = []
    o = runner.build_options(SETTINGS, sink)
    assert o.tools == ["Agent"] and o.setting_sources == []
    assert o.max_turns == 8 and o.max_budget_usd == 0.5
    assert o.permission_mode == "dontAsk"
    assert cast(Any, o.mcp_servers)["kb"]["headers"] == {"X-MCP-Token": "tok-secret"}
    assert o.env == {"ANTHROPIC_API_KEY": "sk-test-secret"}
    assert o.agents is not None and set(o.agents) == {"research", "review"}
    assert o.agents["review"].tools == [
        "mcp__kb__validate_citation",
        "mcp__kb__get_article_section",
    ]
    assert "get_related_articles" not in str(o.agents["review"].tools)
    assert "evidence-synthesis" in str(o.system_prompt)


@pytest.mark.asyncio
async def test_run_streams_progress_retrieved_then_result() -> None:
    msgs = [assistant("Agent"), assistant("mcp__kb__search_literature"), result()]
    events = await collect(fake_query(msgs, sink_ids=[1, 2]))
    kinds = [(e.type, getattr(e, "name", None)) for e in events]
    assert kinds[0] == ("progress", "Agent")
    assert ("progress", "search_literature") in kinds
    assert [e.passage_ids for e in events if e.type == "retrieved"] == [[1, 2]]
    last = events[-1]
    assert last.type == "result" and last.final is False  # type: ignore[union-attr]
    assert (
        last.turns == 3 and last.cost_usd == 0.12 and last.usage.cache_read_tokens == 2
    )  # type: ignore[union-attr]
    assert last.draft.citations[0].passage_id == 1  # type: ignore[union-attr]


def tool_use(tool_id: str, name: str) -> AssistantMessage:
    block = ToolUseBlock(id=tool_id, name=name, input={})
    return AssistantMessage(content=[block], model="m")


def tool_done(tool_id: str) -> UserMessage:
    return UserMessage(content=[ToolResultBlock(tool_use_id=tool_id, content="ok")])


class Clock:
    """A fake monotonic clock that moves only when told to."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_tool_events_carry_the_real_duration() -> None:
    clock = Clock()

    async def q(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        yield tool_use("a", "mcp__kb__search_literature")
        yield tool_use("b", "mcp__kb__get_article_section")  # runs at the same time
        clock.now += 1.25
        yield tool_done("a")
        clock.now += 0.5
        yield tool_done("b")
        yield result()

    events = [
        e async for e in runner.run_agent("q?", SETTINGS, sdk_query=q, clock=clock)
    ]
    tools = [(e.name, e.latency_ms) for e in events if e.type == "progress"]
    assert tools == [("search_literature", 1250), ("get_article_section", 1750)]


@pytest.mark.asyncio
async def test_a_tool_without_a_result_is_reported_when_the_run_ends() -> None:
    clock = Clock()

    async def q(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        yield tool_use("a", "mcp__kb__search_literature")
        clock.now += 2
        yield result()

    events = [
        e async for e in runner.run_agent("q?", SETTINGS, sdk_query=q, clock=clock)
    ]
    progress = [e for e in events if e.type == "progress"]
    assert [(e.name, e.latency_ms) for e in progress] == [("search_literature", 2000)]
    assert events[-1].type == "result"  # the tool event comes before the result


def test_elapsed_ms_rounds_and_is_never_negative() -> None:
    assert runner.elapsed_ms(1.0, 1.0004) == 0
    assert runner.elapsed_ms(1.0, 2.2346) == 1235
    assert runner.elapsed_ms(5.0, 4.0) == 0


@pytest.mark.asyncio
async def test_progress_events_carry_no_draft_text() -> None:
    events = await collect(fake_query([assistant("Agent"), result()]))
    dumped = " ".join(e.model_dump_json() for e in events if e.type == "progress")
    assert "Weight fell" not in dumped


@pytest.mark.asyncio
async def test_subagent_boundaries() -> None:
    start = SystemMessage(subtype="task_started", data={})
    stop = SystemMessage(subtype="task_notification", data={})
    events = await collect(fake_query([start, stop, result()]))
    assert [e.event for e in events if e.type == "progress"] == [
        "subagent_start",
        "subagent_stop",
    ]  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_invalid_or_missing_draft_is_error() -> None:
    bad = await collect(
        fake_query(
            [result({"answer": "x", "citations": [{"passage_id": 0, "quote": "q"}]})]
        )
    )
    assert bad[-1].type == "error"
    missing = await collect(fake_query([result(None)]))
    assert missing[-1].type == "error"
    failed = await collect(fake_query([result(DRAFT, is_error=True)]))
    assert failed[-1].type == "error" and failed[-1].cost_usd == 0.12  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_no_result_message_is_error() -> None:
    events = await collect(fake_query([assistant("Agent")]))
    assert events[-1].type == "error"


def test_usage_from_handles_none() -> None:
    assert runner.usage_from(None).input_tokens == 0


def test_tool_progress_strips_prefix() -> None:
    assert (
        runner.tool_progress("mcp__kb__validate_citation").name == "validate_citation"
    )
    assert runner.tool_progress("Task").event == "subagent_start"


def test_system_prompt_has_skill_and_output_format() -> None:
    p = runner.system_prompt()
    assert "supervisor" in p and "Evidence synthesis" in p and "exact" in p


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["sk-test-secret", "tok-secret"])
async def test_secrets_never_in_events(key: str) -> None:
    events = await collect(fake_query([assistant("Agent"), result()]))
    assert all(key not in e.model_dump_json() for e in events)


def test_build_options_wires_flow_hooks_and_foreground_agents() -> None:
    o = runner.build_options(SETTINGS, [])
    assert o.agents is not None
    assert all(a.background is False for a in o.agents.values())
    assert len(o.hooks["PreToolUse"][0].hooks) == 2  # type: ignore[index]
    assert any(m.matcher == "Agent|Task" for m in o.hooks["PostToolUse"])  # type: ignore[index]


def test_system_prompt_states_flow_order() -> None:
    p = runner.system_prompt()
    assert p.index('subagent_type "research"') < p.index('subagent_type "review"')
    assert p.index('subagent_type "review"') < p.index("5. Give the final output")
    assert "background" in p


@pytest.mark.asyncio
async def test_final_before_review_is_rejected_then_allowed() -> None:
    """The real flow hooks, driven through the mocked SDK query."""
    verdicts: list[dict[str, Any]] = []

    async def q(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        pre = options.hooks["PreToolUse"][0].hooks[1]
        post_kb = options.hooks["PostToolUse"][0].hooks[0]
        post_flow = options.hooks["PostToolUse"][1].hooks[0]
        final = {"tool_name": "StructuredOutput", "tool_input": DRAFT}
        resp = {"passages": [{"passage_id": 1}]}
        await post_kb(
            {"tool_name": "mcp__kb__search_literature", "tool_input": {}, "tool_response": resp},
            None, {},
        )  # fmt: skip
        await post_flow(
            {"tool_name": "Agent", "tool_input": {"subagent_type": "research"}},
            None,
            {},
        )
        verdicts.append(await pre(final, None, {}))  # no review yet
        await post_flow(
            {"tool_name": "Agent", "tool_input": {"subagent_type": "review"}}, None, {}
        )
        verdicts.append(await pre(final, None, {}))  # after review
        yield result()

    events = await collect(q)
    denied = verdicts[0]["hookSpecificOutput"]["permissionDecision"]
    assert denied == "deny" and verdicts[1] == {}
    assert events[-1].type == "result"


# --- tools_unavailable: the run fails instead of letting the supervisor abstain ----------


def init(*servers: dict[str, str]) -> SystemMessage:
    return SystemMessage(subtype="init", data={"mcp_servers": list(servers)})


def refusal(text: str, is_error: bool = True) -> UserMessage:
    block = ToolResultBlock(tool_use_id="t1", content=text, is_error=is_error)
    return UserMessage(content=[block])


ZERO_TOOLS = (
    "Agent 'research' would be spawned with zero tools - refusing. "
    "Its tools list resolved to nothing: unrecognized [mcp__kb__search_literature]"
)


@pytest.mark.parametrize("status", ["failed", "needs-auth", "disabled"])
@pytest.mark.asyncio
async def test_failed_kb_server_fails_the_run_before_any_model_work(
    status: str,
) -> None:
    events = await collect(
        fake_query(
            [init({"name": "kb", "status": status}), assistant("Agent"), result()]
        )
    )
    assert [(e.type, getattr(e, "reason", None)) for e in events] == [
        ("error", "tools_unavailable")
    ]


@pytest.mark.asyncio
async def test_kb_server_missing_from_init_fails_the_run() -> None:
    events = await collect(
        fake_query([init({"name": "other", "status": "connected"}), result()])
    )
    assert events[-1].type == "error" and events[-1].reason == "tools_unavailable"  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_connected_kb_server_lets_the_run_go_on() -> None:
    events = await collect(
        fake_query([init({"name": "kb", "status": "connected"}), result()])
    )
    assert events[-1].type == "result"


@pytest.mark.asyncio
async def test_subagent_with_zero_tools_fails_the_run() -> None:
    msgs = [
        assistant("Agent"),
        refusal(ZERO_TOOLS),
        assistant("StructuredOutput"),
        result(),
    ]
    events = await collect(fake_query(msgs))
    assert events[-1].type == "error" and events[-1].reason == "tools_unavailable"  # type: ignore[union-attr]
    assert not any(e.type == "result" for e in events)  # no abstention is released


@pytest.mark.asyncio
async def test_other_tool_errors_do_not_fail_the_run() -> None:
    msgs = [refusal("permission denied"), refusal(ZERO_TOOLS, is_error=False), result()]
    events = await collect(fake_query(msgs))
    assert events[-1].type == "result"


def test_helpers_ignore_other_messages() -> None:
    assert not runner.kb_server_failed(SystemMessage(subtype="task_started", data={}))
    assert not runner.kb_server_failed(SystemMessage(subtype="init", data={}))
    assert not runner.subagent_has_no_tools(UserMessage(content="plain text"))
    assert runner.tools_unavailable().reason == runner.TOOLS_UNAVAILABLE
