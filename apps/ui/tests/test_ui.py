"""UI tests. The API is mocked with httpx.MockTransport: no network, no paid calls."""

import asyncio
import json
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from core.contracts import ResearchResult, RunEvent, RunStatus
from ui import render
from ui.app import (
    ABOUT,
    CSS,
    HEADER_PX,
    NO_CITATIONS,
    SIDEBAR_WIDTH,
    TEAL,
    Update,
    _tuple,
    build_ui,
    run_question,
)
from ui.client import ApiClient, ApiFailure, failure_from_response
from ui.settings import UiSettings, load_ui_settings
from ui.sse import SseParser, parse_event

RUN = uuid.uuid4()
SESSION = uuid.uuid4()
URL = "https://europepmc.org/article/PMC/PMC1"


def ev(type_: str, **kw: Any) -> RunEvent:
    return RunEvent.model_validate(
        {"run_id": str(RUN), "seq": kw.pop("seq", 0), "type": type_, **kw}
    )


def final(status: str, **kw: Any) -> RunEvent:
    return ev("final", result={"run_id": str(RUN), "status": status, **kw})


def sse(events: list[RunEvent]) -> str:
    return "".join(
        f"event: {e.type}\nid: {e.seq}\ndata: {e.model_dump_json()}\n\n" for e in events
    )


CITATION = {
    "document_id": "PMC1",
    "passage_id": 7,
    "source_url": URL,
    "section": "results",
    "quote": "-15.2%",
}
OK = final(
    "succeeded",
    answer="Weight fell 15.2%.",
    citations=[CITATION],
    limitations=["One trial."],
)


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> ApiClient:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://api"
    )
    return ApiClient(UiSettings(local_user="alice"), http)


def api(events: list[RunEvent], seen: list[httpx.Request] | None = None) -> ApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201,
                json={"session_id": str(SESSION), "created_at": "2026-12-20T00:00:00Z"},
            )
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"run_id": str(RUN), "status": "queued"})
        return httpx.Response(
            200, text=sse(events), headers={"content-type": "text/event-stream"}
        )

    return make_client(handler)


def collect(
    client: ApiClient, q: str = "q?", history: Any = None, sid: str = ""
) -> list[Update]:
    async def go() -> list[Update]:
        return [u async for u in run_question(client, q, "agentic", history or [], sid)]

    return asyncio.run(go())


# --- SSE parsing ---------------------------------------------------------------------------


def test_sse_parses_events_split_across_chunks_and_crlf() -> None:
    text = sse(
        [
            ev("stage", stage="searching"),
            ev("tool", tool="search_literature", latency_ms=5, seq=1),
        ]
    )
    p = SseParser()
    got: list[RunEvent] = []
    for i in range(0, len(text), 7):
        got += p.feed(text[i : i + 7])
    assert [e.type for e in got] == ["stage", "tool"]
    crlf = SseParser().feed(text.replace("\n", "\r\n"))
    assert len(crlf) == 2


def test_sse_ignores_comments_and_bad_data_and_joins_multiline_data() -> None:
    e = ev("stage", stage="reading")
    j = e.model_dump_json()
    cut = j.index(
        ","
    )  # split between two JSON tokens: newline-joined data is still valid JSON
    got = SseParser().feed(
        f": ping\n\ndata: not json\n\ndata: {j[:cut]}\ndata: {j[cut:]}\n\n"
    )
    assert got == [e]
    assert parse_event(j) == e
    assert parse_event("{}") is None


# --- rendering -----------------------------------------------------------------------------


def test_render_each_final_status() -> None:
    assert render.final_message(OK.result) == "Weight fell 15.2%."  # type: ignore[arg-type]
    ab = final("abstained", answer="Insufficient evidence.").result
    assert ab and render.final_message(ab) == "Insufficient evidence."
    bl = final("blocked").result
    assert bl and "blocked" in render.final_message(bl)
    fa = final("failed").result
    assert fa and "failed" in render.final_message(fa)


def test_citations_show_id_section_and_link() -> None:
    assert OK.result
    md = render.citations_markdown(OK.result)
    assert "[P7]" in md and "results" in md and f"]({URL})" in md
    assert render.limitations_markdown(OK.result) == "- One trial."
    empty = ResearchResult(run_id=RUN, status=RunStatus.FAILED)
    assert render.citations_markdown(empty) == "_No citations._"


def test_status_markdown_and_counter() -> None:
    md = render.status_markdown(
        [
            ev("stage", stage="planning"),
            ev("tool", tool="search_literature", latency_ms=12),
        ]
    )
    assert "planning" in md and "`search_literature` (12 ms)" in md
    assert "Waiting" in render.status_markdown([])
    assert render.counter_label("abc") == "3/2000"
    assert render.status_line(ev("warning")) and render.status_line(ev("error"))


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("quota", "Daily limit"),
        ("kill_switch", "paused"),
        ("screening_unavailable", "unavailable"),
        ("validation", "Invalid"),
        ("conflict", "Conflict"),
        ("unauthenticated", "Not signed in"),
        ("not_found", "Not found"),
        ("network", "Cannot reach"),
        ("other", "went wrong"),
    ],
)
def test_error_message(kind: Any, text: str) -> None:
    assert text in render.error_message(ApiFailure(kind))


# --- client and error codes ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (429, {"detail": {"code": "quota_exceeded"}}, "quota"),
        (429, {"detail": {"code": "kill_switch"}}, "kill_switch"),
        (503, {"detail": {"code": "screening_unavailable"}}, "screening_unavailable"),
        (503, None, "screening_unavailable"),
        (401, None, "unauthenticated"),
        (404, None, "not_found"),
        (409, {"detail": {"code": "idempotency_conflict"}}, "conflict"),
        (422, {"detail": [{"msg": "x"}]}, "validation"),
        (500, None, "other"),
    ],
)
def test_failure_from_response(status: int, body: Any, kind: str) -> None:
    r = (
        httpx.Response(status, json=body)
        if body is not None
        else httpx.Response(status, text="x")
    )
    assert failure_from_response(r).kind == kind


def test_error_codes_reach_the_page_as_messages() -> None:
    def quota(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201,
                json={"session_id": str(SESSION), "created_at": "2026-12-20T00:00:00Z"},
            )
        return httpx.Response(429, json={"detail": {"code": "quota_exceeded"}})

    last = collect(make_client(quota))[-1]
    assert "Daily limit" in last.history[-1]["content"]

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert "Cannot reach" in collect(make_client(down))[-1].history[-1]["content"]

    def unavailable(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201,
                json={"session_id": str(SESSION), "created_at": "2026-12-20T00:00:00Z"},
            )
        return httpx.Response(503, json={"detail": {"code": "screening_unavailable"}})

    assert "unavailable" in collect(make_client(unavailable))[-1].history[-1]["content"]


def test_stream_error_status_maps_to_failure() -> None:
    client = make_client(
        lambda _r: httpx.Response(429, json={"detail": {"code": "kill_switch"}})
    )

    async def go() -> None:
        async for _ in client.stream_events(RUN):
            pass

    with pytest.raises(ApiFailure) as info:
        asyncio.run(go())
    assert info.value.kind == "kill_switch"


def test_client_sends_identity_and_fresh_idempotency_key_each_question() -> None:
    seen: list[httpx.Request] = []
    client = api([OK], seen)
    first = collect(client)
    collect(client, sid=first[-1].session_id)
    posts = [r for r in seen if r.method == "POST" and r.url.path.endswith("/messages")]
    keys = [json.loads(r.content)["idempotency_key"] for r in posts]
    assert len(keys) == 2 and keys[0] != keys[1]
    assert all(r.headers["X-Local-User-Sub"] == "alice" for r in seen)
    assert (
        sum(r.url.path == "/v1/sessions" for r in seen) == 1
    )  # the second question reused it
    assert json.loads(posts[0].content)["mode"] == "agentic"


def test_session_created_once_and_reused() -> None:
    seen: list[httpx.Request] = []
    client = api([OK], seen)
    sid = collect(client)[-1].session_id
    collect(client, sid=sid)
    assert sum(r.url.path == "/v1/sessions" for r in seen) == 1


def test_post_message_rejects_overlong_question() -> None:
    client = api([])
    with pytest.raises(ApiFailure) as info:
        asyncio.run(client.post_message(SESSION, "x" * 2001, "agentic"))
    assert info.value.kind == "validation"


# --- the handler -----------------------------------------------------------------------------


def test_handler_streams_status_then_answer_and_citations() -> None:
    updates = collect(
        api(
            [
                ev("stage", stage="searching"),
                ev("tool", tool="search_literature", latency_ms=3, seq=1),
                OK,
            ]
        )
    )
    assert updates[0].textbox == ""  # question box cleared
    assert any("searching" in u.status for u in updates)
    last = updates[-1]
    assert last.history[0] == {"role": "user", "content": "q?"}
    assert last.history[-1]["content"] == "Weight fell 15.2%."
    assert "[P7]" in last.citations and "One trial." in last.limitations
    assert "Finished: **succeeded**" in last.status


@pytest.mark.parametrize("status", ["blocked", "failed"])
def test_handler_blocked_and_failed_have_no_citations(status: str) -> None:
    last = collect(api([final(status)]))[-1]
    assert last.citations == NO_CITATIONS
    assert last.history[-1]["content"] in (render.BLOCKED, render.FAILED)


def test_handler_abstained_shows_fixed_message() -> None:
    last = collect(api([final("abstained", answer="Insufficient evidence.")]))[-1]
    assert last.history[-1]["content"] == "Insufficient evidence."


def test_handler_stream_without_final() -> None:
    last = collect(api([ev("error")]))[-1]
    assert last.history[-1]["content"] == render.NO_FINAL


def test_handler_ignores_empty_and_overlong_questions() -> None:
    assert collect(api([OK]), q="   ")[0].history == []
    assert collect(api([OK]), q="x" * 2001)[0].history == []


# --- settings and page -----------------------------------------------------------------------


def test_settings_defaults_and_env() -> None:
    s = load_ui_settings({})
    assert s.local_user == "local-dev" and s.port == 7860
    s = load_ui_settings(
        {"UI_LOCAL_USER": " bob ", "API_URL": "http://x", "UI_PORT": "9000"}
    )
    assert (s.local_user, s.api_url, s.port) == ("bob", "http://x", 9000)


def _blocks(demo: Any) -> list[Any]:
    return list(demo.blocks.values())


def test_build_ui_has_required_parts() -> None:
    demo = build_ui(api([]))
    blocks = _blocks(demo)
    tabs = [b.label for b in blocks if type(b).__name__ == "Tab"]
    assert tabs == ["Status", "Citations", "Limitations"]
    values = [getattr(b, "value", "") for b in blocks]
    assert (
        render.header_html() in values
        and render.LIMITATIONS_PANEL in values
        and ABOUT in values
    )
    radio = next(b for b in blocks if type(b).__name__ == "Radio")
    assert radio.value == "agentic" and [c[1] for c in radio.choices] == [
        "agentic",
        "baseline",
    ]


def test_layout_is_a_chat_with_a_right_sidebar_and_a_composer() -> None:
    demo = build_ui(api([]))
    blocks = _blocks(demo)
    side = next(b for b in blocks if type(b).__name__ == "Sidebar")
    assert (side.position, side.width, side.open) == ("right", 480, True)
    assert demo.fill_height is True
    box = next(b for b in blocks if type(b).__name__ == "Textbox")
    assert (box.lines, box.max_lines, box.max_length) == (2, 8, 2000)
    chat = next(b for b in blocks if type(b).__name__ == "Chatbot")
    assert chat.elem_id == "ls-chat"
    chips = [b for b in blocks if "ls-chip" in (getattr(b, "elem_classes", None) or [])]
    assert [c.value for c in chips] == [
        "STEP 5 weight loss",
        "SUSTAIN 6 cardiovascular",
        "Unanswerable (ibuprofen dose)",
    ]
    # no page scroll: the CSS fixes the page height, and only the chat scrolls
    assert SIDEBAR_WIDTH == 480 and "padding-right: 480px" in CSS
    assert "max-width: 800px" not in CSS and "padding: 8px 24px 0" in CSS  # full width
    assert "margin-bottom: 16px" in CSS and "font-size: 16px" in CSS
    assert "overflow: hidden" in CSS and "#ls-main" in CSS and "font-size: 19px" in CSS


def test_example_chips_show_only_while_the_chat_is_empty() -> None:
    empty = _tuple(Update([], "", NO_CITATIONS, "", "", None))
    assert empty[-1]["visible"] is True
    full = _tuple(
        Update([{"role": "user", "content": "q"}], "", NO_CITATIONS, "", "s", "")
    )
    assert full[-1]["visible"] is False
    assert len(full) == 7 and full[5] == ""


def test_header_bar_has_name_tagline_and_research_pill() -> None:
    html = render.header_html()
    assert '<span class="ls-name">LifeSci Research Intelligence</span>' in html
    assert "Grounded GLP-1 trial answers" in html
    assert "Research use only \u00b7 Not medical advice" in html
    assert html.index("ls-name") < html.index("ls-tagline") < html.index("ls-pill")
    assert "<script" not in html and "<img" not in html  # fixed text only


def _luminance(hex_colour: str) -> float:
    rgb = [int(hex_colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_header_css_is_a_teal_bar_with_readable_text_in_any_theme() -> None:
    assert TEAL == "#0F4C5C" and HEADER_PX == 52 and 48 <= HEADER_PX <= 56
    assert f"background: {TEAL}" in CSS and f"height: {HEADER_PX}px" in CSS
    assert "text-transform: uppercase" in CSS and "letter-spacing: 0.05em" in CSS
    assert "font-weight: 700" in CSS and "font-size: 19px" in CSS
    assert (
        "overflow: hidden" in CSS and "text-overflow: ellipsis" in CSS
    )  # nothing spills
    assert (
        f"height: calc(100vh - {HEADER_PX}px)" in CSS
    )  # the main column fills the rest
    # the colours are fixed, so contrast does not depend on the light or dark theme
    assert _contrast("#FFFFFF", TEAL) >= 7  # name
    assert _contrast("#D3E4E8", TEAL) >= 4.5  # tagline
    pill_background = "#316573"  # white at 14% over the teal
    assert _contrast("#E3EEF1", pill_background) >= 4.5  # pill text
    for colour in ("#FFFFFF", "#D3E4E8", "#E3EEF1"):
        assert colour in CSS
