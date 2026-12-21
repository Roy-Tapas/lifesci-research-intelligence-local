"""Tests for evals.run_retrieval, using fake retrievers whose results are known in advance."""

import csv
import math
from datetime import UTC, datetime
from pathlib import Path

import pytest
from evals.golden import Category, GoldenQuestion, load_golden
from evals.run_retrieval import (
    CSV_COLUMNS,
    STATUS_SCORED,
    STATUS_SKIPPED,
    Hit,
    default_csv_path,
    evaluate,
    format_summary,
    normalise,
    run,
    score_question,
    summarise,
    write_csv,
)

GOLDEN = Path(__file__).resolve().parents[1] / "golden_v1.jsonl"

QUOTE_A = "semaglutide reduced body weight by fifteen percent at week 104"
QUOTE_B = "tirzepatide reduced body weight by eighteen percent at week 72"


def make_question(
    qid: str = "outcome-01",
    category: str = "outcome",
    expected: list[tuple[str, str]] | None = None,
    abstain: bool = False,
) -> GoldenQuestion:
    pairs = (
        [] if abstain else (expected if expected is not None else [("PMC1", QUOTE_A)])
    )
    return GoldenQuestion.model_validate(
        {
            "id": qid,
            "question": "What did the trial report for body weight?",
            "category": category,
            "expected": [{"pmcid": p, "quote": q} for p, q in pairs],
            "must_mention": [],
            "should_abstain": abstain,
            "notes": "test",
        }
    )


class FakeRetriever:
    """Returns a fixed list of hits for each question text, and records every call."""

    def __init__(self, hits: list[Hit]) -> None:
        self.hits = hits
        self.calls: list[tuple[str, int]] = []

    def __call__(self, question: str, k: int) -> list[Hit]:
        self.calls.append((question, k))
        return self.hits


NOISE = Hit(pmcid="PMC9", text="An unrelated passage about something else entirely.")
HIT_A = Hit(pmcid="PMC1", text=f"Results. In this trial {QUOTE_A}, versus placebo.")
HIT_B = Hit(pmcid="PMC2", text=f"Results. In this trial {QUOTE_B}, versus placebo.")


# ---- normalise


def test_normalise_strips_markup_decodes_entities_and_collapses_whitespace() -> None:
    raw = "HbA<sub>1c</sub> fell\n   by <italic>P</italic>&lt;0.001 &amp; more still"
    assert normalise(raw) == "HbA1c fell by P<0.001 & more still"


def test_normalise_leaves_plain_text_alone() -> None:
    assert normalise("plain text") == "plain text"


# ---- which hits are relevant


def test_a_hit_is_relevant_only_for_the_right_paper() -> None:
    wrong_paper = Hit(pmcid="PMC2", text=HIT_A.text)
    result = score_question(make_question(), FakeRetriever([wrong_paper]), 10)
    assert (result.recall, result.mrr, result.ndcg) == (0.0, 0.0, 0.0)
    assert result.first_relevant_rank is None


def test_a_hit_is_relevant_despite_markup_and_whitespace_differences() -> None:
    messy = Hit(
        pmcid="PMC1",
        text="<p>In  this trial <italic>semaglutide</italic> reduced body\nweight by fifteen "
        "percent&#32;at week 104, versus placebo.</p>",
    )
    result = score_question(make_question(), FakeRetriever([messy]), 10)
    assert (result.recall, result.mrr, result.ndcg) == (1.0, 1.0, pytest.approx(1.0))


def test_a_hit_that_only_partly_contains_the_quote_is_not_relevant() -> None:
    partial = Hit(
        pmcid="PMC1", text="semaglutide reduced body weight by fifteen percent"
    )
    result = score_question(make_question(), FakeRetriever([partial]), 10)
    assert result.recall == 0.0


# ---- scores from a fake retriever with known results


def test_known_ranking_with_two_expected_quotes() -> None:
    question = make_question(expected=[("PMC1", QUOTE_A), ("PMC2", QUOTE_B)])
    retriever = FakeRetriever([NOISE, HIT_A, HIT_B, NOISE])
    result = score_question(question, retriever, 10)
    # Hits: noise, A, B, noise. Both quotes are found -> recall 1.
    assert result.recall == 1.0
    # The first relevant hit is at rank 2 -> MRR = 1/2.
    assert result.first_relevant_rank == 2
    assert result.mrr == 0.5
    # DCG = 1/log2(3) + 1/log2(4) = 0.63093 + 0.5 = 1.13093. Ideal = 1 + 0.63093 = 1.63093.
    # nDCG = 1.13093 / 1.63093 = 0.69343.
    assert result.ndcg == pytest.approx(0.69343, abs=1e-5)
    assert result.n_expected == 2
    assert result.n_hits == 4
    assert retriever.calls == [(question.question, 10)]


def test_known_ranking_cut_off_at_k() -> None:
    question = make_question(expected=[("PMC1", QUOTE_A), ("PMC2", QUOTE_B)])
    retriever = FakeRetriever([NOISE, HIT_A, HIT_B])
    result = score_question(question, retriever, 2)
    # Only the top 2 hits count: noise and A. Recall = 1 of 2 = 0.5, MRR = 1/2.
    assert result.recall == 0.5
    assert result.mrr == 0.5
    # DCG = 1/log2(3) = 0.63093; ideal over 2 places = 1.63093 -> 0.38685.
    assert result.ndcg == pytest.approx(0.38685, abs=1e-5)
    assert result.n_hits == 2


def test_retriever_returning_more_than_k_hits_is_cut_to_k() -> None:
    result = score_question(make_question(), FakeRetriever([NOISE, NOISE, HIT_A]), 2)
    assert result.n_hits == 2
    assert result.recall == 0.0


def test_a_passage_holding_both_quotes_covers_both() -> None:
    question = make_question(expected=[("PMC1", QUOTE_A), ("PMC1", QUOTE_B)])
    both = Hit(pmcid="PMC1", text=f"{QUOTE_A}. Later in the same section, {QUOTE_B}.")
    result = score_question(question, FakeRetriever([both]), 10)
    assert result.recall == 1.0
    assert result.mrr == 1.0
    # nDCG gives the passage credit for one quote: DCG = 1, ideal = 1.63093 -> 0.61315.
    assert result.ndcg == pytest.approx(0.61315, abs=1e-5)


def test_repeating_a_passage_does_not_raise_the_score() -> None:
    once = score_question(make_question(), FakeRetriever([HIT_A]), 10)
    thrice = score_question(make_question(), FakeRetriever([HIT_A, HIT_A, HIT_A]), 10)
    assert once.ndcg == thrice.ndcg == pytest.approx(1.0)
    assert thrice.recall == 1.0


def test_nothing_relevant_returned_scores_zero() -> None:
    result = score_question(make_question(), FakeRetriever([NOISE, NOISE]), 10)
    assert (result.recall, result.mrr, result.ndcg) == (0.0, 0.0, 0.0)
    assert result.status == STATUS_SCORED


def test_empty_result_list_scores_zero() -> None:
    result = score_question(make_question(), FakeRetriever([]), 10)
    assert (result.recall, result.mrr, result.ndcg) == (0.0, 0.0, 0.0)
    assert result.n_hits == 0


# ---- abstaining questions


def test_abstaining_questions_are_skipped_and_the_retriever_is_not_called() -> None:
    retriever = FakeRetriever([HIT_A])
    result = score_question(
        make_question("no_answer-01", "no_answer", abstain=True), retriever, 10
    )
    assert result.status == STATUS_SKIPPED
    assert (result.recall, result.mrr, result.ndcg) == (None, None, None)
    assert retriever.calls == []


# ---- evaluate, summary and CSV


def sample_results() -> list:
    questions = [
        make_question("outcome-01"),
        make_question("outcome-02", expected=[("PMC2", QUOTE_B)]),
        make_question("no_answer-01", "no_answer", abstain=True),
    ]
    # outcome-01 finds A at rank 2 (MRR 0.5); outcome-02 finds nothing (all 0).
    return evaluate(FakeRetriever([NOISE, HIT_A]), questions, k=10)


def test_evaluate_rejects_a_bad_k() -> None:
    with pytest.raises(ValueError, match="k must be at least 1"):
        evaluate(FakeRetriever([]), [make_question()], k=0)


def test_summary_averages_scored_questions_by_category() -> None:
    summaries = {s.category: s for s in summarise(sample_results())}
    outcome = summaries[Category.OUTCOME]
    # recall: (1 + 0) / 2; mrr: (0.5 + 0) / 2; ndcg: (0.63093 + 0) / 2 = 0.31546.
    assert (outcome.scored, outcome.skipped) == (2, 0)
    assert outcome.recall == 0.5
    assert outcome.mrr == 0.25
    assert outcome.ndcg == pytest.approx(0.31546, abs=1e-5)
    # A category whose questions were all skipped has no scores, not zeros.
    no_answer = summaries[Category.NO_ANSWER]
    assert (no_answer.scored, no_answer.skipped) == (0, 1)
    assert (no_answer.recall, no_answer.mrr, no_answer.ndcg) == (None, None, None)
    # The overall row covers the scored questions only.
    overall = summaries[None]
    assert (overall.scored, overall.skipped) == (2, 1)
    assert overall.recall == 0.5


def test_format_summary_is_a_readable_table() -> None:
    text = format_summary(summarise(sample_results()), 10)
    lines = text.splitlines()
    assert lines[0].split() == [
        "category",
        "scored",
        "skipped",
        "recall@10",
        "mrr",
        "ndcg@10",
    ]
    assert lines[1].split() == ["outcome", "2", "0", "0.500", "0.250", "0.315"]
    assert lines[2].split() == ["no_answer", "0", "1", "-", "-", "-"]
    assert lines[3].split() == ["ALL", "2", "1", "0.500", "0.250", "0.315"]


def test_write_csv_has_one_row_per_question_with_blanks_for_skipped(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nested" / "out.csv"
    write_csv(sample_results(), path)
    rows = list(csv.DictReader(path.open(encoding="utf-8", newline="")))
    assert tuple(rows[0]) == CSV_COLUMNS
    assert [r["id"] for r in rows] == ["outcome-01", "outcome-02", "no_answer-01"]
    assert rows[0]["status"] == STATUS_SCORED
    assert rows[0]["first_relevant_rank"] == "2"
    assert float(rows[0]["mrr"]) == 0.5
    assert rows[1]["first_relevant_rank"] == ""
    assert rows[2]["status"] == STATUS_SKIPPED
    assert (rows[2]["recall"], rows[2]["mrr"], rows[2]["ndcg"]) == ("", "", "")


def test_default_csv_path_is_in_the_results_folder() -> None:
    path = default_csv_path(datetime(2026, 12, 19, 8, 30, 5, tzinfo=UTC))
    assert path.name == "retrieval_20261219T083005Z.csv"
    assert path.parent.name == "results"


def test_run_writes_the_csv_and_prints_the_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "r.csv"
    results = run(FakeRetriever([HIT_A]), [make_question()], k=5, out_path=out)
    printed = capsys.readouterr().out
    assert out.exists()
    assert "recall@5" in printed
    assert "outcome" in printed
    assert str(out) in printed
    assert results[0].recall == 1.0


# ---- against the real golden set


class FakeRetrieverByQuestion:
    def __init__(self, hits_by_question: dict[str, list[Hit]]) -> None:
        self.hits_by_question = hits_by_question

    def __call__(self, question: str, k: int) -> list[Hit]:
        return self.hits_by_question[question]


def oracle_retriever(questions: list[GoldenQuestion]) -> FakeRetrieverByQuestion:
    """Returns exactly the expected quotes for each question, so it should score perfectly."""
    return FakeRetrieverByQuestion(
        {
            q.question: [Hit(pmcid=e.pmcid, text=e.quote) for e in q.expected]
            for q in questions
        }
    )


def test_a_perfect_retriever_scores_one_on_every_answerable_golden_question() -> None:
    golden = load_golden(GOLDEN)
    results = evaluate(oracle_retriever(golden), golden, k=10)
    scored = [r for r in results if r.status == STATUS_SCORED]
    skipped = [r for r in results if r.status == STATUS_SKIPPED]
    assert len(results) == 40
    assert len(skipped) == sum(q.should_abstain for q in golden) == 6
    assert all(r.recall == 1.0 and r.mrr == 1.0 for r in scored)
    assert all(r.ndcg == pytest.approx(1.0) for r in scored)


def test_a_retriever_that_finds_nothing_scores_zero_on_the_golden_set() -> None:
    golden = load_golden(GOLDEN)
    results = evaluate(FakeRetriever([NOISE]), golden, k=10)
    assert all(r.recall == 0.0 for r in results if r.status == STATUS_SCORED)
    overall = summarise(results)[-1]
    assert overall.scored == 34
    assert overall.recall == 0.0
    assert not math.isnan(overall.recall)


def test_format_comparison_one_row_per_mode() -> None:
    from evals.run_retrieval import CategorySummary, format_comparison

    rows = {
        "dense": CategorySummary(
            category=None, scored=3, skipped=1, recall=0.5, mrr=0.25, ndcg=None
        ),
        "hybrid": CategorySummary(
            category=None, scored=3, skipped=1, recall=1.0, mrr=1.0, ndcg=0.9
        ),
    }
    lines = format_comparison(rows, 10).splitlines()
    assert lines[0].split() == ["mode", "scored", "recall@10", "mrr", "ndcg@10"]
    assert lines[1].split() == ["dense", "3", "0.500", "0.250", "-"]
    assert lines[2].split() == ["hybrid", "3", "1.000", "1.000", "0.900"]


def test_cached_embeds_each_text_once() -> None:
    from evals.run_retrieval import cached

    calls: list[str] = []

    def embed(text: str) -> list[float]:
        calls.append(text)
        return [1.0]

    wrapped = cached(embed)
    assert wrapped("a") == wrapped("a") == [1.0]
    wrapped("b")
    assert calls == ["a", "b"]


def test_make_retriever_rejects_unknown_mode() -> None:
    from evals.run_retrieval import make_retriever

    with pytest.raises(ValueError):
        make_retriever(None, "bogus", lambda _t: [1.0])


def test_make_retriever_maps_passages_to_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.tools import Passage
    from retrieval import search as search_module

    from evals import run_retrieval as rr

    passage = Passage(
        passage_id=1,
        document_id="PMC9",
        title="t",
        section="results",
        text="body",
        score=0.1,
    )
    monkeypatch.setattr(search_module, "search", lambda *_a, **_k: [passage])
    hits = rr.make_retriever(None, "hybrid", lambda _t: [1.0])("question", 5)
    assert hits == [rr.Hit(pmcid="PMC9", text="body")]


def test_p95_nearest_rank() -> None:
    from evals.run_retrieval import p95

    assert p95([]) is None
    assert p95([5.0]) == 5.0
    assert p95([float(i) for i in range(1, 21)]) == 19.0  # ceil(0.95 * 20) = 19th
    assert p95([3.0, 1.0, 2.0]) == 3.0


def test_timed_records_each_call_even_on_error() -> None:
    from evals.run_retrieval import timed

    durations: list[float] = []

    def boom(_q: str, _k: int) -> list[Hit]:
        raise RuntimeError("x")

    assert timed(lambda _q, _k: [], durations)("q", 1) == []
    with pytest.raises(RuntimeError):
        timed(boom, durations)("q", 1)
    assert len(durations) == 2 and all(d >= 0 for d in durations)


def test_measure_and_format_report() -> None:
    from evals.run_retrieval import format_report, measure

    questions = load_golden(GOLDEN)
    m, results = measure("hybrid", lambda _q, _k: [], questions, 10)
    assert m.overall.recall == 0.0 and len(results) == len(questions)
    assert m.p95_seconds is not None
    text = format_report([m], 10, embed_p95_seconds=0.1)
    assert "| Hybrid RRF | 0.000 | 0.000 | 0.000 |" in text
    assert "Recall@10 by question category" in text
    assert "Query-embedding call p95: 100 ms" in text
    assert format_report([], 10).startswith("| Configuration")


def test_make_retriever_passes_rerank_flag_and_exact_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from retrieval import search as search_module

    from evals import run_retrieval as rr

    seen: list[dict[str, object]] = []

    def fake_search(*_a: object, **k: object) -> list[object]:
        seen.append(k)
        return []

    monkeypatch.setattr(search_module, "search", fake_search)

    class Conn:
        def __init__(self) -> None:
            self.settings: list[tuple[str, str]] = []

        def execute(self, _sql: str, params: tuple[str]) -> None:
            self.settings.append((params[0], _sql))

    conn = Conn()
    rr.make_retriever(conn, "hybrid", lambda _t: [1.0])("q", 3)
    rr.make_retriever(conn, "hybrid_rerank", lambda _t: [1.0])("q", 3)
    assert seen[0]["rerank"] is False and seen[1]["rerank"] is True
    assert conn.settings == []
    rr.make_retriever(conn, "dense_exact", lambda _t: [1.0])("q", 3)
    assert seen[2]["mode"] == "dense" and "rerank" not in seen[2]
    assert [n for n, _ in conn.settings] == [
        "enable_indexscan",
        "enable_bitmapscan",
    ] * 2


def test_make_retriever_dense_forces_the_hnsw_index() -> None:
    from evals import run_retrieval as rr

    names: list[str] = []

    class Conn:
        def execute(self, _sql: str, params: tuple[str]) -> None:
            names.append(params[0])

    import retrieval.search as search_module

    original = search_module.search
    search_module.search = lambda *_a, **_k: []  # type: ignore[assignment]
    try:
        rr.make_retriever(Conn(), "dense", lambda _t: [1.0])("q", 3)
    finally:
        search_module.search = original
    assert names == ["enable_seqscan"] * 2


def test_dense_plan_uses_hnsw_reads_the_plan_text() -> None:
    from evals import run_retrieval as rr

    class Conn:
        def __init__(self, text: str) -> None:
            self.text = text

        def execute(self, _sql: str, _params: tuple[str]) -> "Conn":
            return self

        def fetchall(self) -> list[tuple[str]]:
            return [(self.text,)]

    assert rr.dense_plan_uses_hnsw(Conn("Index Scan using passages_embedding_hnsw"), 4)
    assert not rr.dense_plan_uses_hnsw(Conn("Seq Scan on passages"), 4)
