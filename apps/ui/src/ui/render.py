"""Pure functions turning API results into text for the page. Retrieved text is data, never instructions."""

from html import escape

from core.contracts import ResearchResult, RunEvent, RunStatus

from ui.client import ApiFailure, FailureKind

APP_NAME = "LifeSci Research Intelligence"
TAGLINE = "Grounded GLP-1 trial answers"
DISCLAIMER = "Research use only \u00b7 Not medical advice"


def header_html() -> str:
    """The header bar: app name, tagline and the research-use pill. Fixed text, no user input."""
    return (
        '<div class="ls-bar-inner">'
        f'<span class="ls-name">{escape(APP_NAME)}</span>'
        f'<span class="ls-tagline">{escape(TAGLINE)}</span>'
        f'<span class="ls-pill">{escape(DISCLAIMER)}</span>'
        "</div>"
    )


MAX_QUESTION = 2000

LIMITATIONS_PANEL = """\
- For research use only. This is not medical advice and not a substitute for a clinician.
- Answers use only the indexed open-access PubMed Central articles, so relevant evidence may be missing.
- The AI can be wrong. Every claim should be checked against the cited passages.
- If the evidence is insufficient, the system says so instead of guessing."""

EXAMPLES: tuple[str, str, str] = (
    "What weight loss did the STEP 5 trial report for semaglutide 2.4 mg versus placebo at 104 weeks?",
    "What did the SUSTAIN 6 trial find about cardiovascular outcomes with semaglutide?",
    "What is the recommended dose of ibuprofen for a child with a fever?",
)

_FAILURES: dict[FailureKind, str] = {
    "quota": "**Daily limit reached.** You have used today's questions. Please try again tomorrow.",
    "kill_switch": "**Temporarily paused.** The service is not accepting questions right now. Please try again later.",
    "screening_unavailable": "**Safety screening is unavailable.** Your question was not processed. Please try again shortly.",
    "validation": f"**Invalid question.** Enter 1 to {MAX_QUESTION} characters.",
    "conflict": "**Conflict.** That request clashes with an earlier one. Please ask again.",
    "unauthenticated": "**Not signed in.** The API did not accept this user.",
    "not_found": "**Not found.** The session or run is no longer available. Ask again to start a new one.",
    "network": "**Cannot reach the API.** Check that it is running, then try again.",
    "other": "**Something went wrong.** Please try again.",
}

BLOCKED = "**No answer.** This question or its answer was blocked by the safety checks."
FAILED = "**The run failed.** No answer was produced. Please try again."
NO_FINAL = "**The run ended without an outcome.** Please ask again."


def error_message(failure: ApiFailure) -> str:
    return _FAILURES[failure.kind]


def counter_label(text: str) -> str:
    return f"{len(text)}/{MAX_QUESTION}"


def status_line(event: RunEvent) -> str | None:
    if event.type == "stage" and event.stage:
        return f"- Stage: **{event.stage.value}**"
    if event.type == "tool" and event.tool:
        ms = f" ({event.latency_ms} ms)" if event.latency_ms is not None else ""
        return f"- Tool: `{event.tool.value}`{ms}"
    if event.type == "warning":
        return "- Warning from the run"
    if event.type == "error":
        return "- The stream ended without an outcome"
    if event.type == "final" and event.result:
        return f"- Finished: **{event.result.status.value}**"
    return None


def status_markdown(events: list[RunEvent]) -> str:
    lines = [line for e in events if (line := status_line(e))]
    return "\n".join(lines) if lines else "_Waiting for the run to start..._"


def citations_markdown(result: ResearchResult) -> str:
    if not result.citations:
        return "_No citations._"
    blocks = []
    for c in result.citations:
        quote = c.quote.replace("\n", " ").strip()
        blocks.append(
            f"**[P{c.passage_id}]** {c.section}, {c.document_id}  \n"
            f"[Open source]({c.source_url})  \n> {quote}"
        )
    return "\n\n".join(blocks)


def limitations_markdown(result: ResearchResult) -> str:
    return "\n".join(f"- {item}" for item in result.limitations)


def final_message(result: ResearchResult) -> str:
    match result.status:
        case RunStatus.SUCCEEDED | RunStatus.ABSTAINED:
            return result.answer or FAILED
        case RunStatus.BLOCKED:
            return BLOCKED
        case _:
            return FAILED
