"""Incremental parser for the API's server-sent events (text/event-stream)."""

from collections.abc import AsyncIterable, AsyncIterator

from core.contracts import RunEvent
from pydantic import ValidationError


class SseParser:
    """Feed text chunks; get back the RunEvents completed so far. Bad events are skipped."""

    def __init__(self) -> None:
        self._buffer = ""
        self._data: list[str] = []

    def feed(self, chunk: str) -> list[RunEvent]:
        self._buffer += chunk
        events: list[RunEvent] = []
        # Normalise line endings; a trailing lone \r may be half of a \r\n, so hold it back.
        text = self._buffer.replace("\r\n", "\n")
        held = ""
        if text.endswith("\r"):
            text, held = text[:-1], "\r"
        text = text.replace("\r", "\n")
        *lines, self._buffer = text.split("\n")
        self._buffer += held
        for line in lines:
            event = self._line(line)
            if event is not None:
                events.append(event)
        return events

    def _line(self, line: str) -> RunEvent | None:
        if line == "":
            data, self._data = "\n".join(self._data), []
            return parse_event(data) if data else None
        if line.startswith(":"):
            return None
        field, _, value = line.partition(":")
        if field == "data":
            self._data.append(value.removeprefix(" "))
        return None


def parse_event(data: str) -> RunEvent | None:
    try:
        return RunEvent.model_validate_json(data)
    except ValidationError:
        return None


async def iter_events(chunks: AsyncIterable[str]) -> AsyncIterator[RunEvent]:
    parser = SseParser()
    async for chunk in chunks:
        for event in parser.feed(chunk):
            yield event
