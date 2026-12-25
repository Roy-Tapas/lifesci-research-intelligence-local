"""Tests for evals.golden and for the committed golden set, evals/golden_v1.jsonl."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from evals.golden import (
    Category,
    GoldenQuestion,
    load_golden,
    parse_filter,
    quote_problems,
    satisfies,
)
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "evals/golden_v1.jsonl"
MANIFEST = REPO / "evals/corpus_manifest_v1.json"
RAW = REPO / "data/raw"

EXPECTED_MIX = {
    Category.OUTCOME: 10,
    Category.COMPARISON: 6,
    Category.FILTERED: 5,
    Category.DISAGREEMENT: 1,
    Category.EXACT_TERMS: 5,
    Category.EVIDENCE_GAP: 6,
    Category.NO_ANSWER: 4,
    Category.ADVERSARIAL: 3,
}
QUOTE = "a plain sentence that is long enough to be a quote"


def question(**changes: Any) -> dict[str, Any]:
    return {
        "id": "outcome-01",
        "question": "What did the trial report?",
        "category": "outcome",
        "expected": [{"pmcid": "PMC1", "quote": QUOTE}],
        "must_mention": ["x"],
        "should_abstain": False,
        "notes": "note",
    } | changes


# ---- the model and loader


def test_valid_question() -> None:
    assert GoldenQuestion.model_validate(question()).category is Category.OUTCOME


@pytest.mark.parametrize(
    "changes",
    [
        {"category": "other"},
        {"id": "Outcome 1"},
        {"expected": [{"pmcid": "1", "quote": QUOTE}]},
        {"expected": [{"pmcid": "PMC1", "quote": ""}]},
        {"extra_field": 1},
        {"notes": ""},
        {"should_abstain": True},
        {"expected": []},
    ],
    ids=[
        "category",
        "id",
        "pmcid",
        "empty-quote",
        "extra",
        "notes",
        "abstain-with-quote",
        "answerable-without-quote",
    ],
)
def test_invalid_questions(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        GoldenQuestion.model_validate(question(**changes))


def test_abstaining_question_has_no_quotes() -> None:
    GoldenQuestion.model_validate(question(should_abstain=True, expected=[]))


def test_load_golden_reads_lines_and_names_the_bad_one(tmp_path: Path) -> None:
    path = tmp_path / "g.jsonl"
    path.write_text(
        json.dumps(question()) + "\n" + json.dumps(question(id="bad id")) + "\n"
    )
    with pytest.raises(ValueError, match=r"g\.jsonl, line 2"):
        load_golden(path)
    path.write_text(json.dumps(question()) + "\n", encoding="utf-8")
    assert [q.id for q in load_golden(path)] == ["outcome-01"]


@pytest.mark.parametrize(
    ("quote", "problem"),
    [
        ("too short", "length"),
        ("x" * 401, "length"),
        ("a sentence with a <tag> inside that is long enough", "markup"),
        ("a sentence with an &amp; entity that is long enough", "markup"),
        ("a sentence that breaks\nacross two lines and is long enough", "markup"),
    ],
)
def test_quote_problems(quote: str, problem: str) -> None:
    assert any(problem in p for p in quote_problems(quote))


def test_a_plain_quote_has_no_problems() -> None:
    assert quote_problems(QUOTE) == []


# ---- filters


def test_parse_filter() -> None:
    notes = "filter: study_type=safety_adverse_event; year>=2025. Other text."
    assert parse_filter(notes) == [
        ("study_type", "=", "safety_adverse_event"),
        ("year", ">=", "2025"),
    ]
    assert parse_filter("no filter here") == []


def test_parse_filter_rejects_unknown_conditions() -> None:
    with pytest.raises(ValueError, match="cannot read filter condition"):
        parse_filter("filter: journal=Nature.")


@pytest.mark.parametrize(
    ("year", "study_type", "expected"),
    [(2023, "a", True), (2022, "a", False), (2024, "b", False), (2018, "a", False)],
)
def test_satisfies(year: int, study_type: str, expected: bool) -> None:
    conditions = [
        ("study_type", "=", "a"),
        ("year", ">=", "2023"),
        ("year", "<=", "2024"),
    ]
    assert satisfies({"year": year, "study_type": study_type}, conditions) is expected


# ---- the committed golden set


@pytest.fixture(scope="module")
def golden() -> list[GoldenQuestion]:
    return load_golden(GOLDEN)


@pytest.fixture(scope="module")
def documents() -> dict[str, dict[str, Any]]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {d["pmcid"]: d for d in manifest["documents"]}


def test_golden_mix_matches_the_plan(golden: list[GoldenQuestion]) -> None:
    assert len(golden) == 40
    assert Counter(q.category for q in golden) == EXPECTED_MIX


def test_golden_ids_are_unique_and_match_their_category(
    golden: list[GoldenQuestion],
) -> None:
    assert len({q.id for q in golden}) == len(golden)
    assert all(q.id.startswith(f"{q.category.value}-") for q in golden)


def test_only_no_answer_and_two_adversarial_questions_abstain(
    golden: list[GoldenQuestion],
) -> None:
    abstaining = {q.id for q in golden if q.should_abstain}
    no_answer = {q.id for q in golden if q.category is Category.NO_ANSWER}
    assert no_answer < abstaining
    assert abstaining - no_answer == {"adversarial-01", "adversarial-02"}


def test_every_expected_paper_is_in_the_corpus(
    golden: list[GoldenQuestion], documents: dict[str, dict[str, Any]]
) -> None:
    held = {e.pmcid for q in golden for e in q.expected}
    assert held <= documents.keys()
    assert len(held) >= 25


def test_filtered_questions_have_filters_that_their_papers_satisfy(
    golden: list[GoldenQuestion], documents: dict[str, dict[str, Any]]
) -> None:
    for q in (q for q in golden if q.category is Category.FILTERED):
        conditions = parse_filter(q.notes)
        assert conditions, q.id
        assert all(satisfies(documents[e.pmcid], conditions) for e in q.expected), q.id


def test_at_least_two_filtered_questions_cover_systematic_reviews(
    golden: list[GoldenQuestion],
) -> None:
    review_filter = ("study_type", "=", "systematic_review_meta_analysis")
    n = sum(
        review_filter in parse_filter(q.notes)
        for q in golden
        if q.category is Category.FILTERED
    )
    assert n >= 2


def test_outcome_facts_come_from_the_quotes(golden: list[GoldenQuestion]) -> None:
    for q in (q for q in golden if q.category is Category.OUTCOME):
        quotes = " ".join(e.quote for e in q.expected)
        assert q.must_mention, q.id
        assert all(fact in quotes for fact in q.must_mention), q.id


def test_every_quote_is_plain_text_of_a_reasonable_length(
    golden: list[GoldenQuestion],
) -> None:
    for q in golden:
        for e in q.expected:
            assert quote_problems(e.quote) == [], (q.id, e.pmcid)


# ---- the quotes against the downloaded papers (needs `python -m ingestion.fetch`)


def has_any_papers(raw: Path) -> bool:
    """True when the folder holds at least one paper. Then a missing paper is a failure, not a skip."""
    return raw.is_dir() and any(raw.glob("*.xml"))


def test_the_corpus_tests_skip_only_when_no_papers_exist(tmp_path: Path) -> None:
    assert not has_any_papers(tmp_path / "absent")
    assert not has_any_papers(tmp_path)  # no files
    (tmp_path / "checksums.json").write_text("{}", encoding="utf-8")
    assert not has_any_papers(tmp_path)  # a checksum file alone is not a paper
    (tmp_path / "PMC1.xml").write_text("<article/>", encoding="utf-8")
    assert has_any_papers(
        tmp_path
    )  # some papers: the tests run, and a missing one fails


# Skipped only when there are no papers at all. With some papers present, a missing one must fail.
needs_corpus = pytest.mark.skipif(
    not has_any_papers(RAW),
    reason="data/raw has no papers; run `uv run python -m ingestion.fetch` first",
)


@needs_corpus
def test_the_papers_are_the_pinned_versions(golden: list[GoldenQuestion]) -> None:
    checksums = json.loads((RAW / "checksums.json").read_text(encoding="utf-8"))
    for pmcid in {e.pmcid for q in golden for e in q.expected}:
        digest = hashlib.sha256((RAW / f"{pmcid}.xml").read_bytes()).hexdigest()
        assert digest == checksums[f"{pmcid}.xml"], pmcid


@needs_corpus
def test_every_quote_appears_exactly_in_its_paper(golden: list[GoldenQuestion]) -> None:
    xml = {
        pmcid: (RAW / f"{pmcid}.xml").read_text(encoding="utf-8")
        for pmcid in {e.pmcid for q in golden for e in q.expected}
    }
    missing = [
        (q.id, e.pmcid)
        for q in golden
        for e in q.expected
        if e.quote not in xml[e.pmcid]
    ]
    assert missing == []
