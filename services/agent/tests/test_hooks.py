"""Tests for lifesci_agent.hooks. Pure: no SDK process, no paid calls."""

import json
from typing import Any

import pytest
from core.contracts import RetrievedEvent
from lifesci_agent import hooks as _hooks

hooks: Any = _hooks  # tests pass partial hook inputs

SEARCH = "mcp__kb__search_literature"
CTX: Any = {"signal": None}


@pytest.mark.asyncio
async def test_pre_denies_large_top_k() -> None:
    out: Any = await hooks.pre_tool_use(
        {"tool_name": SEARCH, "tool_input": {"query": "abc", "top_k": 21}},
        None,
        CTX,
    )
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.asyncio
async def test_pre_denies_long_query_and_unknown_tool() -> None:
    long_q: Any = await hooks.pre_tool_use(
        {"tool_name": SEARCH, "tool_input": {"query": "x" * 501}},
        None,
        CTX,
    )
    assert long_q["hookSpecificOutput"]["permissionDecision"] == "deny"
    bash: Any = await hooks.pre_tool_use(
        {"tool_name": "Bash", "tool_input": {}}, None, CTX
    )
    assert bash["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.asyncio
async def test_pre_allows_valid_call() -> None:
    out = await hooks.pre_tool_use(
        {
            "tool_name": SEARCH,
            "agent_id": "a1",
            "tool_input": {"query": "x" * 500, "top_k": 20},
        },
        None,
        CTX,
    )
    assert out == {}


def test_check_tool_call_allows_subagent_tool() -> None:
    assert hooks.check_tool_call("Agent", {"prompt": "x"}) is None


def test_passage_ids_from_text_block_wrapper() -> None:
    body = json.dumps(
        {"passages": [{"passage_id": 5}, {"passage_id": 7}, {"passage_id": 5}]}
    )
    response = {"content": [{"type": "text", "text": body}]}
    assert hooks.passage_ids_from(SEARCH, {}, response) == [5, 7]


def test_passage_ids_from_structured_and_string_and_junk() -> None:
    assert hooks.passage_ids_from(
        "x", {}, {"structuredContent": {"passages": [{"passage_id": 3}]}}
    ) == [3]
    assert hooks.passage_ids_from(
        "x", {}, json.dumps({"passages": [{"passage_id": 4}]})
    ) == [4]
    assert hooks.passage_ids_from("x", {}, "not json") == []
    assert (
        hooks.passage_ids_from(
            "x", {}, {"passages": [{"passage_id": "9"}, {"passage_id": -1}, 3]}
        )
        == []
    )


def test_passage_ids_from_validate_citation() -> None:
    name = "mcp__kb__validate_citation"
    assert hooks.passage_ids_from(name, {"passage_id": 8}, {"exists": True}) == [8]
    assert hooks.passage_ids_from(name, {"passage_id": 8}, {"exists": False}) == []


@pytest.mark.asyncio
async def test_post_hook_records_only_kb_results() -> None:
    sink: list[RetrievedEvent] = []
    post = hooks.make_post_tool_use(sink)
    resp = {"structuredContent": {"passages": [{"passage_id": 11}]}}
    await post(
        {"tool_name": SEARCH, "tool_input": {}, "tool_response": resp}, None, CTX
    )
    await post(
        {"tool_name": "Bash", "tool_input": {}, "tool_response": resp}, None, CTX
    )
    await post(
        {"tool_name": SEARCH, "tool_input": {}, "tool_response": "junk"}, None, CTX
    )
    assert [e.passage_ids for e in sink] == [[11]]


@pytest.mark.asyncio
async def test_pre_denies_kb_tools_on_main_thread_only() -> None:
    call = {"tool_name": SEARCH, "tool_input": {"query": "abc"}}
    main: Any = await hooks.pre_tool_use(call, None, CTX)
    assert main["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert await hooks.pre_tool_use({**call, "agent_id": "a1"}, None, CTX) == {}


def test_structured_output_tool_is_allowed() -> None:
    assert hooks.check_tool_call("StructuredOutput", {}, in_subagent=False) is None


# --- flow: research -> review -> final -------------------------------------------------


def _state(research: int = 0, review: int = 0, retrieved: tuple[int, ...] = ()) -> Any:
    return hooks.FlowState(
        research_calls=research, review_calls=review, retrieved=set(retrieved)
    )


def test_final_with_citations_before_review_is_denied() -> None:
    out = {"answer": "a [P1].", "citations": [{"passage_id": 1, "quote": "q"}]}
    reason = hooks.check_flow(_state(1, 0, (1,)), "StructuredOutput", out)
    assert reason and "review" in reason


def test_final_after_research_and_review_is_allowed() -> None:
    assert hooks.check_flow(_state(1, 1, (1, 2)), "StructuredOutput", {}) is None


def test_abstain_after_research_with_passages_but_no_review_is_denied() -> None:
    abstain = {"answer": "cannot answer", "citations": []}
    assert hooks.check_flow(_state(1, 0, (1, 2)), "StructuredOutput", abstain)


def test_abstain_with_no_research_is_allowed() -> None:
    abstain = {"answer": "out of scope", "citations": []}
    assert hooks.check_flow(_state(), "StructuredOutput", abstain) is None


def test_abstain_after_research_with_zero_passages_is_allowed() -> None:
    abstain = {"answer": "nothing found", "citations": []}
    assert hooks.check_flow(_state(1, 0, ()), "StructuredOutput", abstain) is None


def test_review_before_research_is_denied() -> None:
    assert hooks.check_flow(_state(), "Agent", {"subagent_type": "review"})
    assert hooks.check_flow(_state(1), "Agent", {"subagent_type": "review"}) is None


def test_third_review_is_denied() -> None:
    call = {"subagent_type": "review"}
    assert hooks.check_flow(_state(1, 1), "Task", call) is None
    assert hooks.check_flow(_state(1, 2), "Task", call)


def test_background_subagent_is_denied() -> None:
    call = {"subagent_type": "research", "run_in_background": True}
    assert hooks.check_flow(_state(), "Agent", call)
    assert hooks.check_flow(_state(), "Agent", {"subagent_type": "research"}) is None


@pytest.mark.asyncio
async def test_flow_post_hook_counts_only_research_and_review() -> None:
    state = _state()
    post = hooks.make_flow_post_tool_use(state)
    for kind in ("research", "review", "other", None):
        await post(
            {"tool_name": "Agent", "tool_input": {"subagent_type": kind}}, None, CTX
        )
    await post(
        {"tool_name": SEARCH, "tool_input": {"subagent_type": "review"}}, None, CTX
    )
    assert (state.research_calls, state.review_calls) == (1, 1)


@pytest.mark.asyncio
async def test_flow_pre_hook_denies_via_sdk_shape() -> None:
    state = _state(1, 0, (4,))
    pre = hooks.make_flow_pre_tool_use(state)
    call = {"tool_name": "StructuredOutput", "tool_input": {"citations": []}}
    denied: Any = await pre(call, None, CTX)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    state.review_calls = 1
    assert await pre(call, None, CTX) == {}


@pytest.mark.asyncio
async def test_post_hook_records_retrieved_in_flow_state() -> None:
    sink: list[RetrievedEvent] = []
    state = _state()
    post = hooks.make_post_tool_use(sink, state)
    resp = {"structuredContent": {"passages": [{"passage_id": 11}, {"passage_id": 12}]}}
    await post(
        {"tool_name": SEARCH, "tool_input": {}, "tool_response": resp}, None, CTX
    )
    assert state.retrieved == {11, 12}


# --- final output: [P<id>] tags must match the citations -------------------------------


LONG_QUOTE = "this quote is long enough to pass the length check"


def _final(answer: str, *ids: int) -> dict[str, Any]:
    return {
        "answer": answer,
        "citations": [{"passage_id": i, "quote": LONG_QUOTE} for i in ids],
    }


def test_tags_matching_citations_are_allowed() -> None:
    out = _final("A [P1]. B [P2][P1].", 1, 2)
    assert hooks.check_flow(_state(1, 1, (1, 2)), "StructuredOutput", out) is None
    assert hooks.check_tags(out) is None


def test_tag_without_citation_is_denied_and_named() -> None:
    reason = hooks.check_flow(
        _state(1, 1, (1, 2)), "StructuredOutput", _final("A [P1] B [P2].", 1)
    )
    assert (
        reason
        and "not in citations: P2" in reason
        and "P1" not in reason.split(":", 1)[1]
    )


def test_citation_without_tag_is_denied_and_named() -> None:
    reason = hooks.check_tags(_final("A [P1].", 1, 7, 3))
    assert reason and "not tagged in the answer: P3, P7" in reason


def test_both_directions_are_named() -> None:
    reason = hooks.check_tags(_final("A [P1] [P2].", 2, 3))
    assert (
        reason
        and "not in citations: P1" in reason
        and "not tagged in the answer: P3" in reason
    )


def test_abstention_with_no_tags_and_no_citations_is_allowed() -> None:
    assert hooks.check_tags(_final("The sources do not say.")) is None
    assert (
        hooks.check_flow(_state(), "StructuredOutput", _final("Out of scope.")) is None
    )


def test_abstention_that_carries_a_tag_is_denied() -> None:
    assert hooks.check_tags(_final("Maybe [P4].")) is not None


def test_check_tags_ignores_malformed_output() -> None:
    assert hooks.check_tags({}) is None
    assert hooks.check_tags({"answer": 1, "citations": []}) is None
    assert hooks.check_tags(
        {"answer": "x [P1]", "citations": ["junk", {"passage_id": True}]}
    )


@pytest.mark.asyncio
async def test_flow_hook_denies_mismatched_final_output() -> None:
    hook = hooks.make_flow_pre_tool_use(_state(1, 1, (1, 2)))
    bad: Any = await hook(
        {"tool_name": "StructuredOutput", "tool_input": _final("A [P1] [P2].", 1)},
        None,
        CTX,
    )
    assert bad["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "P2" in bad["hookSpecificOutput"]["permissionDecisionReason"]
    ok = await hook(
        {"tool_name": "StructuredOutput", "tool_input": _final("A [P1].", 1)}, None, CTX
    )
    assert ok == {}


# --- final output: verbatim quotes, and one log line per denial --------------------------

TEXT_132 = "in the semaglutide group (n = 152) versus -2.6% with placebo (n = 152)"
TEXT_134 = "estimated mean (standard error (s.e.)) change in body weight was −15.2%"


def _quoted(*pairs: tuple[int, str]) -> dict[str, Any]:
    tags = " ".join(f"[P{pid}]" for pid, _ in pairs)
    return {
        "answer": f"Result {tags}.",
        "citations": [{"passage_id": pid, "quote": q} for pid, q in pairs],
    }


def _ready(texts: dict[int, str]) -> Any:
    state = _state(1, 1, tuple(texts))
    state.texts.update(texts)
    return state


def test_passage_texts_from_search_and_section_results() -> None:
    response = {
        "passages": [
            {"passage_id": 5, "text": "abc"},
            {"passage_id": 6},
            {"passage_id": True, "text": "x"},
        ]
    }
    assert hooks.passage_texts_from(response) == {5: "abc"}
    assert hooks.passage_texts_from("not json") == {}


@pytest.mark.asyncio
async def test_post_hook_stores_passage_texts_in_flow_state() -> None:
    state = _state()
    post = hooks.make_post_tool_use([], state)
    await post(
        {
            "tool_name": SEARCH,
            "tool_input": {},
            "tool_response": {"passages": [{"passage_id": 5, "text": "abc"}]},
        },
        None,
        CTX,
    )
    assert state.texts == {5: "abc"} and state.retrieved == {5}


def test_verbatim_quote_with_unicode_differences_is_allowed() -> None:
    state = _ready({132: TEXT_132, 134: TEXT_134})
    out = _quoted((132, TEXT_132), (134, TEXT_134.replace("\u2212", "-")))
    assert hooks.check_flow(state, "StructuredOutput", out) is None


def test_quote_that_skips_a_parenthetical_is_denied_and_named() -> None:
    state = _ready({132: TEXT_132, 134: TEXT_134})
    out = _quoted(
        (132, "in the semaglutide group versus -2.6% with placebo"),
        (134, TEXT_134),
    )
    reason = hooks.check_flow(state, "StructuredOutput", out)
    assert reason and "P132" in reason and "P134" not in reason and "verbatim" in reason


def test_abbreviated_quote_is_denied() -> None:
    state = _ready({134: TEXT_134})
    out = _quoted((134, "estimated mean (s.e.) change in body weight"))
    assert hooks.check_quotes(state.texts, out) is not None


def test_invented_quote_is_denied() -> None:
    state = _ready({132: TEXT_132})
    assert hooks.check_quotes(state.texts, _quoted((132, "something never written")))


def test_quote_for_a_passage_not_seen_is_left_to_g6() -> None:
    assert hooks.check_quotes({}, _quoted((9, "anything"))) is None


def test_tag_and_quote_problems_are_reported_together() -> None:
    state = _ready({132: TEXT_132})
    out = {
        "answer": "x [P132] [P5]",
        "citations": [
            {
                "passage_id": 132,
                "quote": "this invented quote is not in the passage at all",
            }
        ],
    }
    reason = hooks.check_flow(state, "StructuredOutput", out)
    assert reason and "P5" in reason and "P132" in reason
    assert (reason.code, reason.ids) == (
        "tag_citation_mismatch,quote_not_verbatim",
        (5, 132),
    )


@pytest.mark.asyncio
async def test_every_denial_logs_one_line_with_code_and_ids_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "model text that must not be logged anywhere"
    state = _ready({132: TEXT_132})
    hook = hooks.make_flow_pre_tool_use(state)
    bad = {
        "answer": f"{secret} [P132]",
        "citations": [{"passage_id": 132, "quote": secret}],
    }
    with caplog.at_level("WARNING", logger="lifesci_agent.hooks"):
        await hook({"tool_name": "StructuredOutput", "tool_input": bad}, None, CTX)
        await hooks.pre_tool_use(
            {"tool_name": f"Evil {secret}", "tool_input": {}}, None, CTX
        )
        await hook(
            {
                "tool_name": "StructuredOutput",
                "tool_input": _quoted((132, TEXT_132)),
            },
            None,
            CTX,
        )
    lines = [r.getMessage() for r in caplog.records]
    assert lines == [
        "agent hook denied: code=quote_not_verbatim ids=[132]",
        "agent hook denied: code=tool_not_allowed ids=[]",
    ]
    assert secret not in caplog.text


# --- quotes must support the claim: length and numbers --------------------------------------


def _supported(answer: str, quote: str) -> dict[str, Any]:
    return {"answer": answer, "citations": [{"passage_id": 132, "quote": quote}]}


def test_fragment_quote_is_denied_with_reason_code_and_id() -> None:
    state = _ready({132: TEXT_132})
    out = _supported("Fell [P132].", "with placebo")  # verbatim, but a fragment
    denial = hooks.check_flow(state, "StructuredOutput", out)
    assert isinstance(denial, hooks.Denial)
    assert (denial.code, denial.ids) == ("quote_too_short", (132,))
    assert "quote_too_short: P132" in denial
    assert "Quote the sentence that contains the numbers you cite" in denial
    assert "with placebo" not in denial  # no model text in the message


def test_number_missing_from_the_quote_is_denied() -> None:
    state = _ready({132: TEXT_132})
    out = _supported("Placebo changed -9.9% [P132].", TEXT_132)
    denial = hooks.check_flow(state, "StructuredOutput", out)
    assert isinstance(denial, hooks.Denial)
    assert (denial.code, denial.ids) == ("number_not_in_quote", (132,))
    assert "number_not_in_quote: P132" in denial and "9.9" not in denial


def test_number_present_after_folding_is_allowed() -> None:
    state = _ready({134: TEXT_134})
    out = {
        "answer": "Weight changed by \u221215.2% [P134].",
        "citations": [{"passage_id": 134, "quote": TEXT_134}],
    }
    assert hooks.check_flow(state, "StructuredOutput", out) is None


def test_both_support_codes_are_reported_together() -> None:
    out = {
        "answer": "Fell 7.7% [P1]. Rose 8.8% [P2].",
        "citations": [
            {"passage_id": 1, "quote": "short one"},
            {"passage_id": 2, "quote": LONG_QUOTE},
        ],
    }
    denial = hooks.check_quote_support(out)
    assert denial is not None
    assert (denial.code, denial.ids) == ("quote_too_short,number_not_in_quote", (1, 2))


def test_quote_support_ignores_malformed_output_and_abstentions() -> None:
    assert hooks.check_quote_support({"answer": 1, "citations": []}) is None
    assert (
        hooks.check_quote_support({"answer": "cannot answer", "citations": []}) is None
    )
