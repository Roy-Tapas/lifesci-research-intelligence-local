from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from core.contracts import (
    AgentEvent,
    CitablePassage,
    DraftCitation,
    DraftResult,
    Run,
    RunLimits,
    RunStatus,
)
from core.gates import (
    INSUFFICIENT_EVIDENCE_MESSAGE,
    MIN_QUOTE_CHARS,
    MIN_QUOTE_WORDS,
    CitationDecision,
    answer_numbers,
    answer_tag_ids,
    budget_exceeded,
    check_citations,
    fold_text,
    locate_quote,
    normalise_whitespace,
    number_in,
    quote_support_problems,
    tag_mismatch,
    text_to_screen,
)
from pydantic import HttpUrl, TypeAdapter, ValidationError

PASSAGE = CitablePassage(
    passage_id=7,
    document_id="PMC123456",
    section="results",
    source_url=HttpUrl("https://europepmc.org/article/PMC/PMC123456"),
    text="Body weight fell by 14.9% with semaglutide\nand by 2.4% with placebo.",
)
SOURCES = {7: PASSAGE}
# A quote long enough for gate G6 (40 characters, 6 words), as the model would write it ...
Q = "Body weight fell by 14.9% with semaglutide and by 2.4% with placebo"
# ... and the same words as stored in the passage (there is a line break in the middle).
Q_STORED = "Body weight fell by 14.9% with semaglutide\nand by 2.4% with placebo"


def draft(*citations: tuple[int, str], answer: str | None = None) -> DraftResult:
    if answer is None:  # the answer tags exactly the cited passages, as G6 requires
        answer = "Weight fell." + "".join(
            f" [P{i}]" for i in dict.fromkeys(i for i, _ in citations)
        )
    return DraftResult(
        answer=answer,
        citations=[DraftCitation(passage_id=i, quote=q) for i, q in citations],
        limitations=["One trial."],
    )


def test_valid_citation_succeeds() -> None:
    decision = check_citations(draft((7, Q)), SOURCES)
    assert decision.status is RunStatus.SUCCEEDED
    assert decision.answer == "Weight fell. [P7]"
    assert decision.limitations == ["One trial."]


def test_citation_fields_come_from_the_stored_passage() -> None:
    (citation,) = check_citations(draft((7, Q)), SOURCES).citations
    assert citation.document_id == PASSAGE.document_id
    assert citation.section == PASSAGE.section
    assert citation.source_url == PASSAGE.source_url


@pytest.mark.parametrize("field", ["document_id", "source_url", "section"])
def test_model_cannot_supply_citation_fields(field: str) -> None:
    with pytest.raises(ValidationError):
        DraftCitation.model_validate({"passage_id": 7, "quote": "q", field: "invented"})


@pytest.mark.parametrize(
    "answer", ["Semaglutide cures obesity.", "The evidence is insufficient.", ""]
)
def test_no_citations_abstains_without_any_model_text(answer: str) -> None:
    decision = check_citations(draft(answer=answer), SOURCES)
    assert decision == CitationDecision(
        status=RunStatus.ABSTAINED, answer=INSUFFICIENT_EVIDENCE_MESSAGE
    )


def test_fake_passage_id_blocks() -> None:
    decision = check_citations(draft((999, Q)), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_passage_not_retrieved_in_this_run_blocks() -> None:
    decision = check_citations(draft((7, Q)), {})
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


@pytest.mark.parametrize(
    "quote",
    ["Body weight fell by 24.9%", "no cardiovascular risk", "body weight fell", "   "],
)
def test_quote_not_in_the_passage_blocks(quote: str) -> None:
    decision = check_citations(draft((7, quote)), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_one_bad_citation_blocks_the_whole_answer() -> None:
    decision = check_citations(draft((7, Q), (999, "Body weight")), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_blank_answer_with_citations_blocks() -> None:
    decision = check_citations(draft((7, Q), answer="  "), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_quote_matches_across_whitespace_differences() -> None:
    decision = check_citations(
        draft((7, "weight fell by 14.9% with semaglutide   and by 2.4% with placebo")),
        SOURCES,
    )
    assert [c.quote for c in decision.citations] == [
        "weight fell by 14.9% with semaglutide\nand by 2.4% with placebo"
    ]  # the stored text, line break included


@pytest.mark.parametrize(
    ("text", "expected"), [("a  b\n\tc", "a b c"), ("  x ", "x"), (" \n ", "")]
)
def test_normalise_whitespace(text: str, expected: str) -> None:
    assert normalise_whitespace(text) == expected


def test_text_to_screen_covers_answer_limitations_and_quotes() -> None:
    decision = check_citations(draft((7, Q)), SOURCES)
    assert text_to_screen(decision) == f"Weight fell. [P7]\n\nOne trial.\n\n{Q_STORED}"


def test_text_to_screen_of_blocked_is_empty() -> None:
    assert text_to_screen(CitationDecision(status=RunStatus.BLOCKED)) == ""


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "final", "answer": "released early"},
        {"kind": "draft", "answer": "a", "status": "succeeded"},
        {"kind": "retrieved", "passage_ids": [7], "run_id": "someone-elses-run"},
        {"kind": "retrieved", "passage_ids": []},
        {"kind": "retrieved", "passage_ids": [0]},
        {"kind": "stage", "stage": "free text for the user"},
        {"kind": "tool", "tool": "shell", "latency_ms": 1},
        {"kind": "usage", "tokens": -1, "est_cost_usd": "0"},
        {"kind": "usage", "tokens": 1, "est_cost_usd": "-1"},
    ],
)
def test_agent_events_reject(event: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter[AgentEvent](AgentEvent).validate_python(event)


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "stage", "stage": "searching"},
        {"kind": "tool", "tool": "search_literature", "latency_ms": 120},
        {"kind": "retrieved", "passage_ids": [7, 9]},
        {"kind": "usage", "tokens": 1200, "est_cost_usd": "0.012"},
        {
            "kind": "draft",
            "answer": "a",
            "citations": [{"passage_id": 7, "quote": "q"}],
        },
    ],
)
def test_agent_events_accept(event: dict[str, Any]) -> None:
    assert (
        TypeAdapter[AgentEvent](AgentEvent).validate_python(event).kind == event["kind"]
    )


@pytest.mark.parametrize(
    ("cost", "tokens", "exceeded"),
    [
        ("0.20", 1000, False),
        ("0.200001", 1000, True),
        ("0.01", 1001, True),
        ("0", 0, False),
    ],
)
def test_budget_exceeded(cost: str, tokens: int, exceeded: bool) -> None:
    limits = RunLimits(
        max_cost_usd=Decimal("0.20"), max_tokens=1000, max_turns=1, timeout_seconds=60
    )
    run = Run(
        run_id=uuid4(),
        session_id=uuid4(),
        idempotency_key="key-0001",
        mode="baseline",
        created_at=datetime.now(UTC),
        tokens=tokens,
        est_cost_usd=Decimal(cost),
    )
    assert budget_exceeded(run, limits) is exceeded


def passage_with(text: str) -> dict[int, CitablePassage]:
    return {7: PASSAGE.model_copy(update={"text": text})}


def test_unicode_minus_in_passage_matches_hyphen_quote_and_keeps_stored_text() -> None:
    sources = passage_with(
        "A mean change of \u221215.2% in body weight was seen at week 68."
    )
    decision = check_citations(
        draft((7, "mean change of -15.2% in body weight was seen")), sources
    )
    assert decision.status is RunStatus.SUCCEEDED
    assert [c.quote for c in decision.citations] == [
        "mean change of \u221215.2% in body weight was seen"
    ]


@pytest.mark.parametrize(
    "dash", ["\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"]
)
def test_dash_variants_match_hyphen(dash: str) -> None:
    sources = passage_with(
        f"Weight was measured at weeks 0{dash}104 of the treatment period"
    )
    quote = "measured at weeks 0-104 of the treatment period"
    assert check_citations(draft((7, quote)), sources).status is RunStatus.SUCCEEDED


def test_non_breaking_space_matches_space() -> None:
    sources = passage_with(
        "participants lost a mean of 15.2\u00a0kg over the whole study period"
    )
    decision = check_citations(
        draft((7, "lost a mean of 15.2 kg over the whole study")), sources
    )
    assert decision.status is RunStatus.SUCCEEDED
    assert (
        decision.citations[0].quote
        == "lost a mean of 15.2\u00a0kg over the whole study"
    )


def test_curly_quotes_match_straight_quotes() -> None:
    sources = passage_with(
        "in the \u201cSTEP 5\u201d trial participants didn\u2019t stop treatment early"
    )
    decision = check_citations(
        draft((7, 'in the "STEP 5" trial participants didn\'t stop treatment')), sources
    )
    assert decision.status is RunStatus.SUCCEEDED


@pytest.mark.parametrize(
    "quote",
    [
        "a change of -99.9%",  # invented
        "A CHANGE OF -15.2%",  # case matters
        "a change of -15.3%",  # one digit off
        "change of 15.2%",  # the minus is missing
        " \u00a0 ",
    ],
)
def test_invented_or_altered_quotes_are_still_blocked(quote: str) -> None:
    sources = passage_with("a change of \u221215.2% in body weight")
    decision = check_citations(draft((7, quote)), sources)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_quote_longer_than_a_citation_allows_is_blocked() -> None:
    text = "word " * 150  # 750 characters
    assert locate_quote(text.strip(), text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a\u2212b \u2013 c", "a-b - c"),
        ("\u201cx\u201d \u2018y\u2019", "\"x\" 'y'"),
        ("a\u00a0\u00a0b\n c", "a b c"),
        ("\ufb01nd", "find"),
        ("e\u0301", "\u00e9"),
        ("  x ", "x"),
    ],
)
def test_fold_text(text: str, expected: str) -> None:
    assert fold_text(text) == expected


def test_locate_quote_returns_the_exact_span() -> None:
    text = "  Intro. Weight fell \u2212 by\n15%  and more."
    assert locate_quote("Weight fell - by 15%", text) == "Weight fell \u2212 by\n15%"
    assert locate_quote("fell", text) == "fell"
    assert locate_quote("nope", text) is None
    assert locate_quote("caf\u00e9", "the cafe\u0301 was") == "cafe\u0301"


def test_answer_tag_ids_and_mismatch() -> None:
    assert answer_tag_ids("a [P1] b [P22][P1] c P3 [P] [p4]") == {1, 22}
    assert tag_mismatch("a [P1] [P2]", [2, 3, 3]) == ([1], [3])
    assert tag_mismatch("none", []) == ([], [])


def test_tag_without_citation_blocks() -> None:
    decision = check_citations(draft((7, Q), answer="Fell [P7] and [P8]."), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_citation_without_tag_blocks() -> None:
    decision = check_citations(draft((7, Q), answer="Weight fell."), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_matching_tags_succeed_and_abstention_without_tags_still_abstains() -> None:
    ok = check_citations(draft((7, Q), answer="Fell [P7]."), SOURCES)
    assert ok.status is RunStatus.SUCCEEDED
    abstain = check_citations(draft(answer="No evidence."), SOURCES)
    assert abstain.status is RunStatus.ABSTAINED
    tagged = check_citations(draft(answer="Maybe [P7]."), SOURCES)
    assert tagged.status is RunStatus.BLOCKED


# --- quotes must support the claim: length and numbers -------------------------------------

LONG = "Body weight fell by 14.9% with semaglutide and by 2.4% with placebo"


def test_quote_limits_are_40_characters_and_6_words() -> None:
    assert (MIN_QUOTE_CHARS, MIN_QUOTE_WORDS) == (40, 6)
    many_short_words = "word " * 7  # 7 words, 34 characters
    assert quote_support_problems("a [P1].", [(1, many_short_words)]) == [
        ("quote_too_short", 1)
    ]
    five_words = "extraordinarily comprehensive randomised controlled clinical"
    assert len(five_words) >= 40
    assert quote_support_problems("a [P1].", [(1, five_words)]) == [
        ("quote_too_short", 1)
    ]
    ok = "one two three four five " + "x" * 16  # 6 words, 40 characters
    assert quote_support_problems("a [P1].", [(1, ok)]) == []


def test_fragment_quote_is_blocked_by_g6() -> None:
    fragment = "with semaglutide and"
    decision = check_citations(draft((7, fragment), answer="Fell [P7]."), SOURCES)
    assert decision == CitationDecision(status=RunStatus.BLOCKED)


def test_number_in_a_tagged_sentence_must_be_in_its_quote() -> None:
    answer = "Weight fell by 14.9% on semaglutide [P7]. Placebo lost 2.4% [P7]."
    assert quote_support_problems(answer, [(7, LONG)]) == []
    wrong = "Weight fell by 15.9% on semaglutide [P7]."
    assert quote_support_problems(wrong, [(7, LONG)]) == [("number_not_in_quote", 7)]
    assert (
        check_citations(draft((7, Q), answer=wrong), SOURCES).status
        is RunStatus.BLOCKED
    )
    assert (
        check_citations(draft((7, Q), answer=answer), SOURCES).status
        is RunStatus.SUCCEEDED
    )


def test_numbers_match_whole_values_and_after_folding() -> None:
    assert number_in("fell by 15.2% overall", "15.2")
    assert not number_in("fell by 15.2% overall", "15")
    assert not number_in("fell by 115.2% overall", "15.2")
    assert number_in(
        "a change of -15.2% here", "15.2"
    )  # an unsigned number matches a signed one
    assert not number_in(
        "a change of 15.2% here", "-15.2"
    )  # a signed one needs its sign
    long = "the estimated mean change in body weight was \u221215.2% with semaglutide"
    assert (
        quote_support_problems("Fell -15.2% [P1].", [(1, long)]) == []
    )  # minus vs hyphen
    assert quote_support_problems("Fell \u221215.2% [P1].", [(1, long)]) == []
    assert quote_support_problems("Fell -12.2% [P1].", [(1, long)]) == [
        ("number_not_in_quote", 1)
    ]


def test_answer_numbers_skip_tags_names_and_years_of_trials() -> None:
    sentence = "In STEP 5 [P12], GLP-1 therapy cut weight 14.9% over 104 weeks (type 2 excluded)."
    assert answer_numbers(sentence) == ["14.9", "104"]
    assert answer_numbers("weeks 0\u2013104 and from -3 to 5") == [
        "0",
        "104",
        "-3",
        "5",
    ]


def test_numbers_are_checked_per_sentence_and_only_where_tagged() -> None:
    answer = "Untagged claims mention 999 patients. Weight fell by 14.9% [P7]."
    assert (
        quote_support_problems(answer, [(7, LONG)]) == []
    )  # 999 is not in a tagged sentence
    # a tag after the full stop still belongs to its sentence
    assert quote_support_problems("Weight fell by 99.9%. [P7]", [(7, LONG)]) == [
        ("number_not_in_quote", 7)
    ]


def test_numbers_in_a_sentence_with_two_tags_may_come_from_either_quote() -> None:
    other = "Placebo produced a mean change of -2.6% in body weight at week 104"
    answer = "Weight fell 14.9% versus 2.6% on placebo [P7][P8]."
    assert quote_support_problems(answer, [(7, LONG), (8, other)]) == []
    wrong = "Weight fell 14.9% versus 3.6% on placebo [P7][P8]."
    assert quote_support_problems(wrong, [(7, LONG), (8, other)]) == [
        ("number_not_in_quote", 7),
        ("number_not_in_quote", 8),
    ]


def test_a_sentence_without_numbers_needs_only_a_long_enough_quote() -> None:
    assert quote_support_problems("Weight fell on semaglutide [P7].", [(7, LONG)]) == []
