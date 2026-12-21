"""SDK hooks: trusted application code that enforces limits and records what was retrieved.

The model cannot skip or alter these. Tool results are untrusted data; we only read integer ids.
"""

import json
import logging
from typing import Any, Self

from claude_agent_sdk import HookContext, HookInput, HookJSONOutput
from core.contracts import Contract, RetrievedEvent, ToolName
from core.gates import (
    MIN_QUOTE_CHARS,
    MIN_QUOTE_WORDS,
    NUMBER_NOT_IN_QUOTE,
    QUOTE_TOO_SHORT,
    locate_quote,
    quote_support_problems,
    tag_mismatch,
)
from pydantic import Field

log = logging.getLogger(__name__)

KB_PREFIX = "mcp__kb__"
KB_TOOLS = [f"{KB_PREFIX}{t.value}" for t in ToolName]
SUBAGENT_TOOLS = ("Agent", "Task")  # the SDK's subagent tool, renamed across versions
STRUCTURED_OUTPUT_TOOL = "StructuredOutput"  # how the SDK returns the final JSON
ALLOWED_TOOLS = [*KB_TOOLS, *SUBAGENT_TOOLS, STRUCTURED_OUTPUT_TOOL]
MAX_TOP_K = 20
MAX_QUERY_CHARS = 500
MAX_REVIEWS = 2  # one review plus at most one revision round


class Denial(str):
    """A reason to deny a call: the message for the model, plus a code and passage ids to log.

    The log line carries only ``code`` and ``ids``, never the message or anything the model wrote.
    """

    code: str
    ids: tuple[int, ...]

    def __new__(cls, message: str, code: str, ids: tuple[int, ...] = ()) -> Self:
        obj = super().__new__(cls, message)
        obj.code = code
        obj.ids = ids
        return obj


def _deny(reason: str) -> HookJSONOutput:
    if isinstance(reason, Denial):
        log.warning("agent hook denied: code=%s ids=%s", reason.code, list(reason.ids))
    else:
        log.warning("agent hook denied: code=other ids=[]")
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def check_tool_call(
    tool_name: str, tool_input: dict[str, Any], in_subagent: bool = True
) -> str | None:
    """A reason to deny the call, or None to allow it.

    The supervisor (not in a subagent) may not use the kb tools: it must delegate.
    """
    if tool_name not in ALLOWED_TOOLS:
        return Denial(f"tool {tool_name!r} is not allowed", "tool_not_allowed")
    if tool_name in KB_TOOLS and not in_subagent:
        return Denial(
            "the supervisor must delegate retrieval to a subagent",
            "supervisor_must_delegate",
        )
    if tool_name == f"{KB_PREFIX}{ToolName.SEARCH_LITERATURE.value}":
        top_k = tool_input.get("top_k")
        if isinstance(top_k, int) and top_k > MAX_TOP_K:
            return Denial(f"top_k must be at most {MAX_TOP_K}", "top_k_too_large")
        query = tool_input.get("query")
        if isinstance(query, str) and len(query) > MAX_QUERY_CHARS:
            return Denial(
                f"query must be at most {MAX_QUERY_CHARS} characters", "query_too_long"
            )
    return None


async def pre_tool_use(
    hook_input: HookInput, tool_use_id: str | None, context: HookContext
) -> HookJSONOutput:
    """Deny disallowed tools, top_k over 20 and queries over 500 characters."""
    name = str(hook_input.get("tool_name", ""))  # type: ignore[call-overload]
    tool_input = hook_input.get("tool_input") or {}  # type: ignore[call-overload]
    reason = check_tool_call(
        name,
        tool_input if isinstance(tool_input, dict) else {},
        in_subagent=bool(hook_input.get("agent_id")),  # type: ignore[call-overload]
    )
    return _deny(reason) if reason else {}


def _payload(response: Any) -> Any:
    """The JSON a tool returned, from whichever wrapper the SDK used. None if not found."""
    if isinstance(response, str):
        try:
            return json.loads(response)
        except ValueError:
            return None
    if isinstance(response, dict):
        for key in ("structuredContent", "structured_content"):
            if isinstance(response.get(key), dict):
                return response[key]
        if "content" in response:
            return _payload(response["content"])
        return response
    if isinstance(response, list):
        for block in response:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                found = _payload(block["text"])
                if found is not None:
                    return found
    return None


def passage_ids_from(
    tool_name: str, tool_input: dict[str, Any], response: Any
) -> list[int]:
    """Passage ids a kb tool returned, in order, without duplicates."""
    payload = _payload(response)
    ids: list[int] = []
    if isinstance(payload, dict):
        for item in payload.get("passages") or []:
            if isinstance(item, dict):
                pid = item.get("passage_id")
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    ids.append(pid)
        if (
            tool_name.endswith(ToolName.VALIDATE_CITATION.value)
            and payload.get("exists") is True
        ):
            pid = tool_input.get("passage_id")
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                ids.append(pid)
    return list(dict.fromkeys(ids))


def passage_texts_from(response: Any) -> dict[int, str]:
    """Passage texts a kb tool returned, by id. Used only to compare quotes, never followed."""
    payload = _payload(response)
    texts: dict[int, str] = {}
    if isinstance(payload, dict):
        for item in payload.get("passages") or []:
            if isinstance(item, dict):
                pid, text = item.get("passage_id"), item.get("text")
                if (
                    isinstance(pid, int)
                    and not isinstance(pid, bool)
                    and pid > 0
                    and isinstance(text, str)
                ):
                    texts[pid] = text
    return texts


class FlowState(Contract):
    """Per-run progress through research -> draft -> review -> final. Mutated only by hooks."""

    research_calls: int = Field(default=0, ge=0)
    review_calls: int = Field(default=0, ge=0)
    retrieved: set[int] = Field(default_factory=set)
    texts: dict[int, str] = Field(default_factory=dict)  # passage text, as retrieved


def _ids(values: list[int]) -> str:
    return ", ".join(f"P{v}" for v in values)


def check_tags(tool_input: dict[str, Any]) -> Denial | None:
    """A reason to deny a final output whose [P<id>] tags differ from its citations, else None.

    Names the ids so the model can fix its draft. The API's gate G6 repeats this check.
    """
    answer = tool_input.get("answer")
    citations = tool_input.get("citations")
    if not isinstance(answer, str) or not isinstance(citations, list):
        return None
    ids = [
        c["passage_id"]
        for c in citations
        if isinstance(c, dict)
        and isinstance(c.get("passage_id"), int)
        and not isinstance(c["passage_id"], bool)
    ]
    missing, extra = tag_mismatch(answer, ids)
    parts = []
    if missing:
        parts.append(f"tagged in the answer but not in citations: {_ids(missing)}")
    if extra:
        parts.append(f"in citations but not tagged in the answer: {_ids(extra)}")
    if not parts:
        return None
    return Denial(
        "the [P<id>] tags in the answer must match the citation passage_ids exactly; "
        + "; ".join(parts)
        + ". Fix the draft and call the final output again.",
        "tag_citation_mismatch",
        tuple(sorted({*missing, *extra})),
    )


def _citation_pairs(tool_input: dict[str, Any]) -> list[tuple[int, str]]:
    citations = tool_input.get("citations")
    pairs: list[tuple[int, str]] = []
    for c in citations if isinstance(citations, list) else []:
        if isinstance(c, dict):
            pid, quote = c.get("passage_id"), c.get("quote")
            if (
                isinstance(pid, int)
                and not isinstance(pid, bool)
                and isinstance(quote, str)
            ):
                pairs.append((pid, quote))
    return pairs


def check_quotes(texts: dict[int, str], tool_input: dict[str, Any]) -> Denial | None:
    """Deny quotes that are not one contiguous excerpt of the passage the agent retrieved.

    Uses the same matcher as gate G6, so the two cannot disagree. A passage whose text was
    not seen is left to G6.
    """
    bad = sorted(
        {
            pid
            for pid, quote in _citation_pairs(tool_input)
            if pid in texts and locate_quote(quote, texts[pid]) is None
        }
    )
    if not bad:
        return None
    return Denial(
        f"the quote for {_ids(bad)} is not a verbatim, unbroken excerpt of that passage. "
        "Copy one contiguous span exactly as written: do not skip, shorten or abbreviate any "
        "words, numbers or parentheses, and do not join separate parts. Use a shorter span if "
        "needed, then call the final output again.",
        "quote_not_verbatim",
        tuple(bad),
    )


def check_quote_support(tool_input: dict[str, Any]) -> Denial | None:
    """Deny quotes that are too short or do not contain the numbers they are cited for.

    The same check as gate G6 (core.gates.quote_support_problems). Names ids and reason codes only.
    """
    answer = tool_input.get("answer")
    if not isinstance(answer, str):
        return None
    problems = quote_support_problems(answer, _citation_pairs(tool_input))
    if not problems:
        return None
    short = sorted({pid for code, pid in problems if code == QUOTE_TOO_SHORT})
    numbers = sorted({pid for code, pid in problems if code == NUMBER_NOT_IN_QUOTE})
    parts = []
    if short:
        parts.append(
            f"quote_too_short: {_ids(short)} (each quote needs at least "
            f"{MIN_QUOTE_CHARS} characters and {MIN_QUOTE_WORDS} words)"
        )
    if numbers:
        parts.append(
            f"number_not_in_quote: {_ids(numbers)} (a number in the sentence tagged with "
            "that id is not in its quote)"
        )
    codes = ",".join(
        code
        for code, present in ((QUOTE_TOO_SHORT, short), (NUMBER_NOT_IN_QUOTE, numbers))
        if present
    )
    return Denial(
        "; ".join(parts)
        + ". Quote the sentence that contains the numbers you cite, copied exactly. "
        "Then call the final output again.",
        codes,
        tuple(sorted({pid for _, pid in problems})),
    )


def check_final_output(state: "FlowState", tool_input: dict[str, Any]) -> Denial | None:
    """Tags, verbatim quotes and quote support, reported together so one retry can fix all."""
    problems = [
        d
        for d in (
            check_tags(tool_input),
            check_quotes(state.texts, tool_input),
            check_quote_support(tool_input),
        )
        if d
    ]
    if not problems:
        return None
    return Denial(
        " ".join(problems),
        ",".join(d.code for d in problems),
        tuple(sorted({i for d in problems for i in d.ids})),
    )


def _subagent_type(tool_input: Any) -> str | None:
    value = tool_input.get("subagent_type") if isinstance(tool_input, dict) else None
    return value if isinstance(value, str) else None


def check_flow(
    state: FlowState, tool_name: str, tool_input: dict[str, Any]
) -> str | None:
    """A reason to deny the call so the run follows research -> review -> final, else None."""
    if tool_name in SUBAGENT_TOOLS:
        if tool_input.get("run_in_background"):
            return Denial(
                "run subagents in the foreground and wait for their result",
                "background_subagent",
            )
        kind = _subagent_type(tool_input)
        if kind == "review":
            if state.research_calls == 0:
                return Denial(
                    "call the research agent before the review agent",
                    "review_before_research",
                )
            if state.review_calls >= MAX_REVIEWS:
                return Denial(
                    "at most one revision round: no further review calls",
                    "review_limit",
                )
    elif tool_name == STRUCTURED_OUTPUT_TOOL:
        if state.retrieved and not state.review_calls:
            return Denial(
                "research retrieved passages: call the review agent on your draft "
                "before the final output, including an abstention",
                "review_required",
            )
        return check_final_output(state, tool_input)
    return None


def make_flow_pre_tool_use(state: FlowState) -> Any:
    """A PreToolUse hook that denies out-of-order calls (see ``check_flow``)."""

    async def flow_pre_tool_use(
        hook_input: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        name = str(hook_input.get("tool_name", ""))  # type: ignore[call-overload]
        tool_input = hook_input.get("tool_input") or {}  # type: ignore[call-overload]
        reason = check_flow(
            state, name, tool_input if isinstance(tool_input, dict) else {}
        )
        return _deny(reason) if reason else {}

    return flow_pre_tool_use


def make_flow_post_tool_use(state: FlowState) -> Any:
    """A PostToolUse hook that counts finished research and review subagent calls."""

    async def flow_post_tool_use(
        hook_input: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        name = str(hook_input.get("tool_name", ""))  # type: ignore[call-overload]
        if name in SUBAGENT_TOOLS:
            kind = _subagent_type(hook_input.get("tool_input"))  # type: ignore[call-overload]
            if kind == "research":
                state.research_calls += 1
            elif kind == "review":
                state.review_calls += 1
        return {}

    return flow_post_tool_use


def make_post_tool_use(
    sink: list[RetrievedEvent], state: FlowState | None = None
) -> Any:
    """A PostToolUse hook that appends a RetrievedEvent to ``sink`` for every kb tool result.

    When ``state`` is given, the retrieved passage ids are also recorded there.
    """

    async def post_tool_use(
        hook_input: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        name = str(hook_input.get("tool_name", ""))  # type: ignore[call-overload]
        if name in KB_TOOLS:
            tool_input = hook_input.get("tool_input") or {}  # type: ignore[call-overload]
            response = hook_input.get("tool_response")  # type: ignore[call-overload]
            ids = passage_ids_from(
                name, tool_input if isinstance(tool_input, dict) else {}, response
            )
            if state is not None:
                state.texts.update(passage_texts_from(response))
            if ids:
                sink.append(RetrievedEvent(passage_ids=ids))
                if state is not None:
                    state.retrieved.update(ids)
        return {}

    return post_tool_use
