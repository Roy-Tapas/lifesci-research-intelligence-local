"""Server-sent events for RunEvent."""

from collections.abc import AsyncIterator
from typing import Any

from core.contracts import RunEvent


def sse_item(event: RunEvent) -> dict[str, Any]:
    """One SSE message: event name is the type, id is seq (for Last-Event-ID), data is the JSON."""
    return {"event": event.type, "id": str(event.seq), "data": event.model_dump_json()}


async def sse_stream(events: AsyncIterator[RunEvent]) -> AsyncIterator[dict[str, Any]]:
    async for event in events:
        yield sse_item(event)


def parse_last_event_id(value: str | None) -> int:
    """The seq after which to resume. A missing or malformed header means from the start."""
    if value is None:
        return -1
    try:
        parsed = int(value)
    except ValueError:
        return -1
    return parsed if parsed >= 0 else -1
