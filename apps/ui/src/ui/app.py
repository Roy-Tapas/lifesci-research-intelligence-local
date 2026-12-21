"""The Gradio page: a thin client of the API (ADR 0017). It never touches the database or the model."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, cast

import gradio as gr
from core.contracts import ResearchResult, RunEvent

from ui import render
from ui.client import ApiClient, ApiFailure
from ui.settings import load_ui_settings

History = list[dict[str, str]]
Mode = Literal["baseline", "agentic"]
NO_CITATIONS = "_Citations appear here after an answer._"


@dataclass
class Update:
    """One yield of the question handler, in the order of the page's outputs."""

    history: History
    status: str
    citations: str
    limitations: str
    session_id: str
    textbox: str | None  # None leaves the box as it is


def _tuple(u: Update) -> tuple[Any, ...]:
    box = gr.skip() if u.textbox is None else u.textbox
    chips = gr.update(
        visible=not u.history
    )  # the example chips show only while the chat is empty
    return (u.history, u.status, u.citations, u.limitations, u.session_id, box, chips)


async def run_question(
    client: ApiClient,
    question: str,
    mode: Mode,
    history: History,
    session_id: str,
) -> AsyncIterator[Update]:
    """Ask one question and yield page updates as the run progresses."""
    question = question.strip()
    if not question or len(question) > render.MAX_QUESTION:
        yield Update(history, "", NO_CITATIONS, "", session_id, None)
        return
    history = [*history, {"role": "user", "content": question}]
    events: list[RunEvent] = []
    result: ResearchResult | None = None
    yield Update(
        history, render.status_markdown(events), NO_CITATIONS, "", session_id, ""
    )
    try:
        if not session_id:  # first question of this browser session
            session_id = str(await client.create_session())
        accepted = await client.post_message(uuid.UUID(session_id), question, mode)
        async for event in client.stream_events(accepted.run_id):
            events.append(event)
            if event.type == "final":
                result = event.result
            yield Update(
                history,
                render.status_markdown(events),
                NO_CITATIONS,
                "",
                session_id,
                None,
            )
    except ApiFailure as failure:
        history = [
            *history,
            {"role": "assistant", "content": render.error_message(failure)},
        ]
        yield Update(
            history, render.status_markdown(events), NO_CITATIONS, "", session_id, None
        )
        return
    if result is None:
        history = [*history, {"role": "assistant", "content": render.NO_FINAL}]
        yield Update(
            history, render.status_markdown(events), NO_CITATIONS, "", session_id, None
        )
        return
    history = [*history, {"role": "assistant", "content": render.final_message(result)}]
    yield Update(
        history,
        render.status_markdown(events),
        render.citations_markdown(result) if result.citations else NO_CITATIONS,
        render.limitations_markdown(result),
        session_id,
        None,
    )


SIDEBAR_WIDTH = 480
HEADER_PX = 52  # the header bar height; the main column fills the rest
TEAL = "#0F4C5C"  # header background, the same in the light and dark themes

CSS = f"""
html, body {{ overflow: hidden !important; height: 100%; font-size: 16px; }}
.gradio-container {{ max-width: none !important; padding: 0 !important; height: 100vh;
  overflow: hidden; font-size: 16px; }}
.gradio-container > .main, .gradio-container .wrap.sidebar-parent {{ height: 100vh; }}
.gradio-container .main, .gradio-container .wrap, .gradio-container .contain {{
  padding: 0 !important; gap: 0 !important; }}
body:has(.sidebar.open.right) .gradio-container {{
  padding-right: {SIDEBAR_WIDTH}px !important; }}
#ls-header {{ background: {TEAL}; color: #FFFFFF; height: {HEADER_PX}px; flex: 0 0 auto;
  padding: 0 !important; border: 0; border-radius: 0; overflow: hidden; display: block; }}
#ls-header .html-container, #ls-header .prose {{ padding: 0 !important; margin: 0 !important;
  max-width: none !important; }}
#ls-header .ls-bar-inner {{ display: flex; align-items: center; gap: 10px; height: {HEADER_PX}px;
  padding: 0 18px; width: 100%; min-width: 0; white-space: nowrap; box-sizing: border-box; }}
#ls-header .ls-name {{ font-size: 19px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.05em; color: #FFFFFF; flex: 0 0 auto; }}
#ls-header .ls-tagline {{ font-size: 14px; font-weight: 400; color: #D3E4E8;
  overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 1 1 auto; }}
#ls-header .ls-pill {{ margin-left: auto; font-size: 12px; font-weight: 400; color: #E3EEF1;
  background: rgba(255, 255, 255, 0.14); border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 999px; padding: 3px 10px; flex: 0 0 auto; }}
@media (max-width: 1200px) {{ #ls-header .ls-tagline {{ display: none; }} }}
#ls-main {{ width: 100%; margin: 0; padding: 8px 24px 0; min-height: 0;
  height: calc(100vh - {HEADER_PX}px); display: flex; flex-direction: column; gap: 8px; }}
#ls-chat {{ flex: 1 1 0; min-height: 0; overflow: auto; }}
#ls-chat .message, #ls-chat .message * {{ font-size: 16px; }}
#ls-chat .message {{ padding: 8px 12px !important; }}
#ls-chips {{ flex: 0 0 auto; gap: 8px; flex-wrap: wrap; }}
#ls-chips button {{ font-size: 14px; padding: 4px 12px; min-width: 0; }}
#ls-composer {{ flex: 0 0 auto; }}
#ls-composer textarea {{ font-size: 16px; }}
#ls-bar {{ flex: 0 0 auto; align-items: center; gap: 8px; margin-bottom: 16px;
  flex-wrap: nowrap !important; justify-content: space-between; }}
#ls-bar > * {{ min-width: 0 !important; flex: 0 0 auto !important; }}
#ls-bar > #ls-count {{ flex: 1 1 auto !important; min-width: 56px !important; }}
#ls-bar #ls-mode {{ width: auto !important; }}
#ls-count, #ls-count p {{ font-size: 16px; margin: 0; opacity: 0.75; }}
#ls-mode label {{ font-size: 16px; padding: 2px 10px; }}
#ls-side, #ls-side * {{ font-size: 16px; }}
#ls-side button[role="tab"] {{ font-size: 16px; }}
#ls-about, #ls-about p {{ font-size: 16px; opacity: 0.8; }}
#ls-about {{ margin-top: 8px; }}
"""

# Close the side panel on narrow screens (Gradio opens it by default).
NARROW_JS = """
() => {
  if (window.innerWidth < 900) {
    const t = document.querySelector('.sidebar .toggle-button');
    if (t) t.click();
  }
}
"""

ABOUT = "Research use only. Answers cite indexed open-access articles only."


def build_ui(client: ApiClient) -> gr.Blocks:
    with gr.Blocks(title=render.APP_NAME, fill_height=True) as demo:
        session = gr.State("")
        with (
            gr.Sidebar(
                label="Details", position="right", width=SIDEBAR_WIDTH, open=True
            ),
            gr.Column(elem_id="ls-side"),
        ):
            with gr.Tabs():
                with gr.Tab("Status"):
                    status = gr.Markdown("_Nothing running._")
                with gr.Tab("Citations"):
                    citations = gr.Markdown(NO_CITATIONS)
                with gr.Tab("Limitations"):
                    limitations = gr.Markdown(render.LIMITATIONS_PANEL)
            gr.Markdown(ABOUT, elem_id="ls-about")
        gr.HTML(render.header_html(), elem_id="ls-header", padding=False)
        with gr.Column(elem_id="ls-main"):
            chat = gr.Chatbot(
                show_label=False,
                container=False,
                elem_id="ls-chat",
                height="100%",
                buttons=[],
                layout="bubble",
            )
            with gr.Row(elem_id="ls-chips") as chips:
                example_buttons = [
                    gr.Button(label, size="sm", elem_classes="ls-chip")
                    for label in (
                        "STEP 5 weight loss",
                        "SUSTAIN 6 cardiovascular",
                        "Unanswerable (ibuprofen dose)",
                    )
                ]
            box = gr.Textbox(
                show_label=False,
                container=False,
                elem_id="ls-composer",
                placeholder="Ask a research question about the indexed literature",
                max_length=render.MAX_QUESTION,
                lines=2,
                max_lines=8,
                submit_btn=True,
            )
            with gr.Row(elem_id="ls-bar"):
                counter = gr.Markdown(render.counter_label(""), elem_id="ls-count")
                mode = gr.Radio(
                    ["agentic", "baseline"],
                    value="agentic",
                    show_label=False,
                    container=False,
                    elem_id="ls-mode",
                )

        async def ask(
            q: str, m: str, h: History, s: str
        ) -> AsyncIterator[tuple[Any, ...]]:
            async for update in run_question(client, q, cast(Mode, m), h, s):
                yield _tuple(update)

        outputs = [chat, status, citations, limitations, session, box, chips]
        box.submit(ask, [box, mode, chat, session], outputs)
        box.change(render.counter_label, box, counter)
        for button, text in zip(example_buttons, render.EXAMPLES, strict=True):
            button.click(lambda t=text: t, None, box)
    return demo


def main() -> None:
    settings = load_ui_settings()
    build_ui(ApiClient(settings)).queue().launch(
        server_name=settings.host, server_port=settings.port, css=CSS, js=NARROW_JS
    )
