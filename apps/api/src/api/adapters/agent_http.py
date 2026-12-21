"""AgentOrchestrator over HTTP: calls the agent service (POST /runs, NDJSON) and maps its
events to core.contracts.AgentEvent.

Everything that comes back is untrusted. Only enum-valued progress, passage ids, usage and one
draft are accepted; anything else is a failed run. The service's own "result" is never final.
"""

import json
import re
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import httpx
from core.contracts import (
    AgentContext,
    AgentEvent,
    DraftResult,
    RetrievedEvent,
    RunLimits,
    Stage,
    StageEvent,
    ToolEvent,
    ToolName,
    UsageEvent,
)
from pydantic import ValidationError

STAGE_OF_TOOL: dict[ToolName, Stage] = {
    ToolName.SEARCH_LITERATURE: Stage.SEARCHING,
    ToolName.GET_ARTICLE_METADATA: Stage.SEARCHING,
    ToolName.GET_RELATED_ARTICLES: Stage.SEARCHING,
    ToolName.GET_ARTICLE_SECTION: Stage.READING,
    ToolName.VALIDATE_CITATION: Stage.REVIEWING,
}


class AgentRunError(Exception):
    """The agent service failed, sent something unusable or ended without a draft."""


def tokens_of(usage: dict[str, Any]) -> int:
    keys = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    return sum(int(usage.get(k) or 0) for k in keys)


def latency_of(obj: dict[str, Any]) -> int:
    """The tool duration the agent measured, in whole milliseconds. Missing or bad means 0."""
    value = obj.get("latency_ms")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(0, round(value))


def map_line(
    obj: dict[str, Any], current: Stage | None
) -> tuple[list[AgentEvent], Stage | None]:
    """Map one NDJSON object. Returns the events and the stage after them.

    A stage event is emitted only when the stage changes. Unknown tool names are dropped, since a
    progress event may carry nothing but enum values. An error object raises AgentRunError.
    """
    kind = obj.get("type")
    events: list[AgentEvent] = []
    if kind == "progress":
        if obj.get("event") != "tool":
            return events, current
        try:
            tool = ToolName(str(obj.get("name")))
        except ValueError:
            return events, current
        stage = STAGE_OF_TOOL[tool]
        if stage != current:
            events.append(StageEvent(stage=stage))
            current = stage
        events.append(ToolEvent(tool=tool, latency_ms=latency_of(obj)))
    elif kind == "retrieved":
        events.append(RetrievedEvent(passage_ids=obj.get("passage_ids") or []))
    elif kind == "result":
        events.append(
            UsageEvent(
                tokens=tokens_of(obj.get("usage") or {}),
                est_cost_usd=Decimal(str(obj.get("cost_usd") or 0)),
            )
        )
        events.append(StageEvent(stage=Stage.DRAFTING))
        events.append(DraftResult.model_validate(obj.get("draft")))
        current = Stage.DRAFTING
    elif kind == "error":
        reason = obj.get("reason")
        if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,40}", reason):
            raise AgentRunError(
                f"agent reported an error: {reason}"
            )  # a code, not free text
        raise AgentRunError("agent reported an error")
    else:
        raise AgentRunError("unknown agent event")
    return events, current


class HttpAgentOrchestrator:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def run(
        self,
        run_id: UUID,
        mode: Literal["baseline", "agentic"],
        question: str,
        context: AgentContext,
        limits: RunLimits,
    ) -> AsyncIterator[AgentEvent]:
        body = {
            "question": question,
            "mode": mode,
            "context": context.model_dump(mode="json"),
            "limits": limits.model_dump(mode="json"),
        }
        yield StageEvent(stage=Stage.PLANNING)
        stage: Stage | None = Stage.PLANNING
        drafted = False
        try:
            async with self.client.stream("POST", "/runs", json=body) as response:
                if response.status_code != 200:
                    raise AgentRunError("agent service refused the run")
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    obj = json.loads(line)
                    if not isinstance(obj, dict):
                        raise AgentRunError("unusable agent event")
                    if obj.get("type") == "error" and obj.get("cost_usd"):
                        # An aborted run still cost money: record it before failing.
                        yield UsageEvent(
                            tokens=0, est_cost_usd=Decimal(str(obj["cost_usd"]))
                        )
                    events, stage = map_line(obj, stage)
                    for event in events:
                        drafted = drafted or isinstance(event, DraftResult)
                        yield event
                    if drafted:
                        return
        except (httpx.HTTPError, json.JSONDecodeError, ValidationError) as exc:
            raise AgentRunError(type(exc).__name__) from exc
        raise AgentRunError("agent ended without a draft")
