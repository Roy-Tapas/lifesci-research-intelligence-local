"""Decision logic for gates that needs no I/O. See docs/architecture/sequences.md.

The API loads the inputs through ports, calls these functions and acts on the result.
"""

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence

from pydantic import Field

from core.contracts import (
    CitablePassage,
    Citation,
    Contract,
    DraftResult,
    Run,
    RunLimits,
    RunStatus,
)

INSUFFICIENT_EVIDENCE_MESSAGE = (
    "The indexed sources do not contain enough evidence to answer this question."
)


class CitationDecision(Contract):
    """The outcome of gate G6.

    succeeded means that the draft may go on to G7. It is not yet released.
    """

    status: RunStatus
    answer: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def budget_exceeded(run: Run, limits: RunLimits) -> bool:
    """Return True if the run's recorded usage, over all attempts, is above a ceiling."""
    return run.est_cost_usd > limits.max_cost_usd or run.tokens > limits.max_tokens


def normalise_whitespace(text: str) -> str:
    """Collapse every run of whitespace to one space, and strip the ends."""
    return " ".join(text.split())


_DASHES = [*range(0x2010, 0x2016), 0x2212, 0xFE58, 0xFE63, 0xFF0D]
_FOLD_TABLE = str.maketrans(
    {
        **dict.fromkeys(map(chr, _DASHES), "-"),
        **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
    }
)
MAX_QUOTE_CHARS = 500  # the limit on Citation.quote


def _fold_piece(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_FOLD_TABLE)


def fold_text(text: str) -> str:
    """Normalise text for the quote check: NFKC, every dash or minus to "-", curly quotes to
    straight ones, and each run of whitespace to one space. Case is kept."""
    return " ".join(_fold_piece(text).split())


def locate_quote(quote: str, text: str) -> str | None:
    """Return the exact stored text that the quote matches, or None.

    The match is a plain, case-sensitive substring test on fold_text of both sides. What is
    returned is the slice of the stored text, so it keeps the passage's own characters.
    Also None for an empty quote, or when the stored slice is too long for a Citation.
    """
    folded_quote = fold_text(quote)
    if not folded_quote:
        return None
    folded: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    i = 0
    while i < len(text):
        j = i + 1
        while j < len(text) and unicodedata.combining(text[j]):
            j += 1  # a base character keeps its combining marks, so NFKC composes them
        for char in _fold_piece(text[i:j]):
            if char.isspace():
                if not folded or folded[-1] == " ":
                    continue
                char = " "
            folded.append(char)
            starts.append(i)
            ends.append(j)
        i = j
    at = "".join(folded).find(folded_quote)
    if at < 0:
        return None
    found = text[starts[at] : ends[at + len(folded_quote) - 1]]
    return found if len(found) <= MAX_QUOTE_CHARS else None


_TAG = re.compile(r"\[P(\d+)\]")

MIN_QUOTE_CHARS = 40
MIN_QUOTE_WORDS = 6
QUOTE_TOO_SHORT = "quote_too_short"
NUMBER_NOT_IN_QUOTE = "number_not_in_quote"

_SENTENCE_BREAK = re.compile(r"(?:(?<=[.!?])\s+(?=[A-Z(])|\n+)")
# Names that contain a number are not claims: "STEP 5", "SUSTAIN-6", "GLP-1", "type 2".
_NAMES_WITH_NUMBERS = re.compile(
    r"\b[A-Z][A-Za-z]*[A-Z][A-Za-z]*[- ]?\d+(?:\.\d+)?\b|\b[Tt]ype \d\b"
)
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")


def answer_numbers(sentence: str) -> list[str]:
    """The numeric values in a sentence, folded ("\u221215.2" becomes "-15.2"). The [P<id>] tags
    and names with numbers in them are left out."""
    text = _NAMES_WITH_NUMBERS.sub(" ", _TAG.sub(" ", fold_text(sentence)))
    return list(dict.fromkeys(_NUMBER.findall(text)))


def number_in(text: str, number: str) -> bool:
    """True if the number occurs in the (folded) text as a whole number: "15" is not in "15.2".
    An unsigned number also matches a negative one ("15.2" is in "-15.2")."""
    pattern = rf"(?<![\w.]){re.escape(number)}(?!\d|\.\d)"
    return re.search(pattern, text) is not None


def quote_support_problems(
    answer: str, quotes: Sequence[tuple[int, str]]
) -> list[tuple[str, int]]:
    """Check that quotes are substantial and carry the numbers they are cited for.

    - quote_too_short: a quote under MIN_QUOTE_CHARS characters or MIN_QUOTE_WORDS words (after
      fold_text).
    - number_not_in_quote: in a sentence of the answer that has [P<id>] tags, a numeric value that
      is in none of the quotes cited for those tags. Reported for each tagged id.

    Returns sorted, unique (reason code, passage id) pairs. Quotes are not otherwise judged here.
    """
    problems: set[tuple[str, int]] = set()
    folded: dict[int, list[str]] = {}
    for pid, quote in quotes:
        text = fold_text(quote)
        folded.setdefault(pid, []).append(text)
        if len(text) < MIN_QUOTE_CHARS or len(text.split()) < MIN_QUOTE_WORDS:
            problems.add((QUOTE_TOO_SHORT, pid))
    for sentence in _SENTENCE_BREAK.split(answer):
        tagged = sorted(int(found) for found in _TAG.findall(sentence))
        if not tagged:
            continue
        cited = " ".join(text for pid in tagged for text in folded.get(pid, []))
        if any(not number_in(cited, n) for n in answer_numbers(sentence)):
            problems.update((NUMBER_NOT_IN_QUOTE, pid) for pid in tagged)
    return sorted(problems)


def answer_tag_ids(answer: str) -> set[int]:
    """The passage ids of the [P<id>] tags in an answer."""
    return {int(found) for found in _TAG.findall(answer)}


def tag_mismatch(
    answer: str, citation_ids: Collection[int]
) -> tuple[list[int], list[int]]:
    """Compare the answer's [P<id>] tags with the cited passage ids.

    Returns (tags with no citation, citations with no tag), each sorted.
    """
    tags, cited = answer_tag_ids(answer), set(citation_ids)
    return sorted(tags - cited), sorted(cited - tags)


def check_citations(
    draft: DraftResult, sources: Mapping[int, CitablePassage]
) -> CitationDecision:
    """Gate G6.

    sources must come from EvidenceRepository.resolve for this run, so that it
    holds only passages that are indexed and were retrieved in the run.

    - No citations: abstained, with a fixed message and none of the model's text.
    - Tags [P<id>] in the answer that differ from the cited IDs, either way: blocked.
    - A quote under 40 characters or 6 words, or a number in a tagged sentence that is not in the
      quotes cited for it (quote_support_problems): blocked.
    - Any cited ID not in sources, any quote that is not in its passage, or an
      empty answer: blocked, with no content.
    - Otherwise: succeeded. Everything in each Citation except the quote comes
      from the stored passage.

    Quotes are compared case-sensitively after fold_text (Unicode NFKC, dash variants, curly
    quotes and whitespace); see locate_quote. The Citation holds the passage's exact text.
    """
    missing, extra = tag_mismatch(draft.answer, [c.passage_id for c in draft.citations])
    if missing or extra:
        return CitationDecision(status=RunStatus.BLOCKED)
    if not draft.citations:
        return CitationDecision(
            status=RunStatus.ABSTAINED, answer=INSUFFICIENT_EVIDENCE_MESSAGE
        )
    if not draft.answer.strip():
        return CitationDecision(status=RunStatus.BLOCKED)

    citations: list[Citation] = []
    for proposed in draft.citations:
        source = sources.get(proposed.passage_id)
        quote = locate_quote(proposed.quote, source.text) if source else None
        if source is None or quote is None:
            return CitationDecision(status=RunStatus.BLOCKED)
        citations.append(
            Citation(
                document_id=source.document_id,
                passage_id=source.passage_id,
                source_url=source.source_url,
                section=source.section,
                quote=quote,
            )
        )
    if quote_support_problems(
        draft.answer, [(c.passage_id, c.quote) for c in draft.citations]
    ):
        return CitationDecision(status=RunStatus.BLOCKED)
    return CitationDecision(
        status=RunStatus.SUCCEEDED,
        answer=draft.answer,
        citations=citations,
        limitations=draft.limitations,
    )


def text_to_screen(decision: CitationDecision) -> str:
    """Return everything gate G7 must screen: answer, limitations and quotes."""
    parts = [decision.answer or "", *decision.limitations]
    parts += [citation.quote for citation in decision.citations]
    return "\n\n".join(part for part in parts if part)


def g6_diagnosis(
    draft: DraftResult, sources: Mapping[int, CitablePassage]
) -> list[str]:
    """Why G6 blocked a draft, as reason codes and passage ids only. Never any model text."""
    reasons: list[str] = []
    if not draft.answer.strip():
        reasons.append("empty_answer")
    missing, extra = tag_mismatch(draft.answer, [c.passage_id for c in draft.citations])
    reasons += [f"tag_citation_mismatch:{pid}" for pid in sorted({*missing, *extra})]
    for cited in draft.citations:
        source = sources.get(cited.passage_id)
        if source is None:
            reasons.append(f"passage_not_retrieved_or_not_indexed:{cited.passage_id}")
        elif locate_quote(cited.quote, source.text) is None:
            reasons.append(f"quote_not_in_passage:{cited.passage_id}")
    quotes = [(c.passage_id, c.quote) for c in draft.citations]
    reasons += [
        f"{code}:{pid}" for code, pid in quote_support_problems(draft.answer, quotes)
    ]
    return reasons
