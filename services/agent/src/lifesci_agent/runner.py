"""Supervisor runtime on the Claude Agent SDK.

A supervisor delegates to a research and a review subagent, which use the MCP server "kb".
Built-in tools and filesystem settings are off. Limits and retrieval records are enforced by
hooks and options in this module, not by prompts. The output is a DraftResult that has been
parsed and validated but has not passed gates G6/G7: it is never a final answer.

The evidence-synthesis Skill is injected into the supervisor system prompt. With
``setting_sources=[]`` the SDK discovers no filesystem skills, so this is the deterministic route.
"""

import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

from claude_agent_sdk import (
    AgentDefinition,
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    SystemMessage,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    query,
)
from core.contracts import Contract, DraftResult, RetrievedEvent, ToolName
from pydantic import Field, ValidationError

from lifesci_agent.agent_settings import AgentSettings
from lifesci_agent.hooks import (
    KB_PREFIX,
    STRUCTURED_OUTPUT_TOOL,
    SUBAGENT_TOOLS,
    FlowState,
    make_flow_post_tool_use,
    make_flow_pre_tool_use,
    make_post_tool_use,
    pre_tool_use,
)
from lifesci_agent.prompts import (
    RESEARCH_PROMPT,
    REVIEW_PROMPT,
    SUPERVISOR_PROMPT,
    load_skill,
)

log = logging.getLogger(__name__)

TOKEN_HEADER = "X-MCP-Token"
KB_SERVER = "kb"
TOOLS_UNAVAILABLE = "tools_unavailable"
BAD_MCP_STATUSES = {"failed", "needs-auth", "disabled"}
SKILL_NAME = "evidence-synthesis"

OUTPUT_INSTRUCTIONS = """\
Final output format: reply with the JSON object required by the output schema: "answer", \
"citations" (each with the integer "passage_id" and the exact "quote" copied word for word \
from that passage, at most 500 characters) and "limitations". When you abstain, citations is \
empty."""

Query = Callable[..., AsyncIterator[Any]]


def _kb(*tools: ToolName) -> list[str]:
    return [f"{KB_PREFIX}{t.value}" for t in tools]


def system_prompt() -> str:
    skill = load_skill(SKILL_NAME)
    return f"{SUPERVISOR_PROMPT}\n\n## Skill: {skill.name}\n{skill.body}\n\n{OUTPUT_INSTRUCTIONS}"


def build_options(
    settings: AgentSettings,
    sink: list[RetrievedEvent],
    state: FlowState | None = None,
) -> ClaudeAgentOptions:
    """Options for one run. Everything not listed is denied.

    ``state`` tracks research -> review -> final; hooks deny out-of-order calls.
    """
    state = state if state is not None else FlowState()
    research_tools = _kb(
        ToolName.SEARCH_LITERATURE,
        ToolName.GET_ARTICLE_METADATA,
        ToolName.GET_ARTICLE_SECTION,
        ToolName.GET_RELATED_ARTICLES,
    )
    review_tools = _kb(ToolName.VALIDATE_CITATION, ToolName.GET_ARTICLE_SECTION)
    return ClaudeAgentOptions(
        model=settings.model,
        system_prompt=system_prompt(),
        tools=[SUBAGENT_TOOLS[0]],  # no built-in tool except the subagent tool
        setting_sources=[],
        allowed_tools=[*_kb(*ToolName), *SUBAGENT_TOOLS, STRUCTURED_OUTPUT_TOOL],
        permission_mode="dontAsk",
        mcp_servers={
            "kb": {
                "type": "http",
                "url": settings.mcp_url,
                "headers": {TOKEN_HEADER: settings.mcp_token.get_secret_value()},
            }
        },
        agents={
            "research": AgentDefinition(
                description="Finds candidate passages with the retrieval tools.",
                prompt=RESEARCH_PROMPT,
                tools=research_tools,
                background=False,  # the supervisor must wait for the candidate list
            ),
            "review": AgentDefinition(
                description="Checks a draft's citations against the passage text.",
                prompt=REVIEW_PROMPT,
                tools=review_tools,
                background=False,
            ),
        },
        max_turns=settings.max_turns,
        max_budget_usd=settings.max_budget_usd,
        env={"ANTHROPIC_API_KEY": settings.anthropic_api_key.get_secret_value()},
        hooks={
            "PreToolUse": [
                HookMatcher(hooks=[pre_tool_use, make_flow_pre_tool_use(state)])
            ],
            "PostToolUse": [
                HookMatcher(
                    matcher=f"{KB_PREFIX}.*", hooks=[make_post_tool_use(sink, state)]
                ),
                HookMatcher(
                    matcher="Agent|Task", hooks=[make_flow_post_tool_use(state)]
                ),
            ],
        },
        output_format={
            "type": "json_schema",
            "schema": DraftResult.model_json_schema(),
        },
    )


class ProgressEvent(Contract):
    """Tool names and subagent boundaries only. Never carries model-written text."""

    type: Literal["progress"] = "progress"
    event: Literal["tool", "subagent_start", "subagent_stop"]
    name: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)  # tool events: start to result


class RetrievedOut(Contract):
    type: Literal["retrieved"] = "retrieved"
    passage_ids: list[int]


class RunUsage(Contract):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)


class ResultOut(Contract):
    """The internal draft. ``final`` is always False: gates G6/G7 have not run."""

    type: Literal["result"] = "result"
    final: Literal[False] = False
    draft: DraftResult
    cost_usd: float
    turns: int
    usage: RunUsage


class ErrorOut(Contract):
    type: Literal["error"] = "error"
    reason: str
    cost_usd: float = 0.0
    turns: int = 0


RunEvent = ProgressEvent | RetrievedOut | ResultOut | ErrorOut


def usage_from(raw: dict[str, Any] | None) -> RunUsage:
    raw = raw or {}
    return RunUsage(
        input_tokens=int(raw.get("input_tokens") or 0),
        output_tokens=int(raw.get("output_tokens") or 0),
        cache_read_tokens=int(raw.get("cache_read_input_tokens") or 0),
        cache_write_tokens=int(raw.get("cache_creation_input_tokens") or 0),
    )


def kb_server_failed(message: SystemMessage) -> bool:
    """True if the session's init message says the kb MCP server did not connect."""
    if message.subtype != "init":
        return False
    servers = message.data.get("mcp_servers")
    if not isinstance(servers, list):
        return False
    for server in servers:
        if isinstance(server, dict) and server.get("name") == KB_SERVER:
            return server.get("status") in BAD_MCP_STATUSES
    return True  # kb was configured but is not listed at all


def subagent_has_no_tools(message: UserMessage) -> bool:
    """True if the SDK refused to start a subagent because its tool list resolved to nothing."""
    if not isinstance(message.content, list):
        return False
    for block in message.content:
        if isinstance(block, ToolResultBlock) and block.is_error:
            text = (
                block.content if isinstance(block.content, str) else str(block.content)
            )
            if "zero tools" in text:
                return True
    return False


def tools_unavailable(cost: float = 0.0) -> ErrorOut:
    log.warning("agent run failed: %s", TOOLS_UNAVAILABLE)
    return ErrorOut(reason=TOOLS_UNAVAILABLE, cost_usd=cost)


def tool_progress(name: str, latency_ms: int | None = None) -> ProgressEvent:
    if name in SUBAGENT_TOOLS:
        return ProgressEvent(event="subagent_start", name=name)
    return ProgressEvent(
        event="tool", name=name.removeprefix(KB_PREFIX), latency_ms=latency_ms
    )


def elapsed_ms(started: float, now: float) -> int:
    """Whole milliseconds between two monotonic readings, never negative."""
    return max(0, round((now - started) * 1000))


def result_event(message: ResultMessage) -> RunEvent:
    """Parse and validate the draft. A bad or missing draft is an error, never a result."""
    cost = float(message.total_cost_usd or 0.0)
    if message.is_error or message.structured_output is None:
        reason = message.terminal_reason or message.subtype or "no structured output"
        return ErrorOut(
            reason=f"run ended without a draft: {reason}",
            cost_usd=cost,
            turns=message.num_turns,
        )
    try:
        draft = DraftResult.model_validate(message.structured_output)
    except ValidationError:
        return ErrorOut(
            reason="draft failed validation", cost_usd=cost, turns=message.num_turns
        )
    return ResultOut(
        draft=draft,
        cost_usd=cost,
        turns=message.num_turns,
        usage=usage_from(message.usage),
    )


async def run_agent(
    question: str,
    settings: AgentSettings,
    sdk_query: Query = query,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncIterator[RunEvent]:
    """Run the supervisor and yield progress, retrieved and result events.

    A kb tool is reported when its result arrives, with the real time it took. A tool that never
    got a result is reported with the time until the run ended.
    """
    pending: dict[str, tuple[str, float]] = {}  # tool_use_id -> (tool name, start)
    sink: list[RetrievedEvent] = []
    options = build_options(settings, sink)

    def drain() -> list[RunEvent]:
        out: list[RunEvent] = [RetrievedOut(passage_ids=e.passage_ids) for e in sink]
        sink.clear()
        return out

    async for message in sdk_query(prompt=question, options=options):
        for event in drain():
            yield event
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    if block.name.startswith(KB_PREFIX):
                        pending[block.id] = (block.name, clock())
                    else:
                        yield tool_progress(block.name)
        elif isinstance(message, UserMessage) and subagent_has_no_tools(message):
            yield tools_unavailable()
            return
        elif isinstance(message, UserMessage) and isinstance(message.content, list):
            for block in message.content:
                if isinstance(block, ToolResultBlock) and block.tool_use_id in pending:
                    name, started = pending.pop(block.tool_use_id)
                    yield tool_progress(name, elapsed_ms(started, clock()))
        elif isinstance(message, SystemMessage):
            if kb_server_failed(message):
                yield tools_unavailable()
                return
            if message.subtype == "task_started":
                yield ProgressEvent(event="subagent_start")
            elif message.subtype == "task_notification":
                yield ProgressEvent(event="subagent_stop")
        elif isinstance(message, ResultMessage):
            for event in drain():
                yield event
            for name, started in pending.values():
                yield tool_progress(name, elapsed_ms(started, clock()))
            yield result_event(message)
            return
    for event in drain():
        yield event
    yield ErrorOut(reason="run ended without a result message")
