"""Score a retriever against the golden set.

A retriever is any callable ``(question, k) -> ranked hits``. Passage IDs do not exist until
Phase 4, so relevance is decided from the text: a hit is relevant to an expected quote when
its ``pmcid`` equals the quote's paper and its text contains the quote, after both are
normalised (markup stripped, entities decoded, whitespace collapsed).

How the metrics read the hits:

* Recall@k is the share of a question's expected quotes that the top k hits contain. A single
  hit that contains two expected quotes covers both.
* MRR is 1 / the rank of the first hit that contains any expected quote.
* nDCG@k gives each hit credit for the first expected quote it contains that no earlier hit
  has already covered, so a repeated passage adds nothing. The ideal ranking has one quote per
  hit, so a hit that holds several quotes scores slightly below 1. Treat nDCG as a lower bound
  when chunks are long.

Questions with ``should_abstain`` have no expected quotes, so they are not scored for recall;
the retriever is not called for them. They still appear in the CSV, marked as skipped.
"""

import argparse
import csv
import html
import math
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from evals.golden import Category, GoldenQuestion, load_golden
from evals.metrics import mrr, ndcg_at_k, recall_at_k

RESULTS_DIR = Path(__file__).resolve().parents[2] / "results"
GOLDEN_PATH = Path(__file__).resolve().parents[2] / "golden_v1.jsonl"
MODES = ("dense", "dense_exact", "bm25", "hybrid", "hybrid_rerank")
_SEARCH_MODE = {
    "dense": "dense", "dense_exact": "dense", "bm25": "bm25",
    "hybrid": "hybrid", "hybrid_rerank": "hybrid",
}  # fmt: skip
MODE_LABELS = {
    "dense": "Dense (HNSW)",
    "dense_exact": "Dense (exact scan)",
    "bm25": "BM25",
    "hybrid": "Hybrid RRF",
    "hybrid_rerank": "Hybrid + rerank",
}
CSV_COLUMNS = (
    "id", "category", "status", "k", "n_expected", "n_hits", "first_relevant_rank",
    "recall", "mrr", "ndcg",
)  # fmt: skip
STATUS_SCORED = "scored"
STATUS_SKIPPED = "skipped_abstain"

_TAG = re.compile(r"<[^>]*>")


class Hit(BaseModel):
    """One retrieved passage."""

    model_config = ConfigDict(frozen=True)

    pmcid: str
    text: str


Retriever = Callable[[str, int], Sequence[Hit]]


class QuestionResult(BaseModel):
    """The scores for one golden question. Metrics are None when the question is skipped."""

    id: str
    category: Category
    status: str
    k: int
    n_expected: int
    n_hits: int
    first_relevant_rank: int | None
    recall: float | None
    mrr: float | None
    ndcg: float | None


class CategorySummary(BaseModel):
    """Mean scores for the scored questions of one category (None when none were scored)."""

    category: Category | None  # None is the overall row
    scored: int
    skipped: int
    recall: float | None
    mrr: float | None
    ndcg: float | None


def normalise(text: str) -> str:
    """Strip markup, decode entities and collapse every run of whitespace to one space."""
    return " ".join(html.unescape(_TAG.sub("", text)).split())


def _finite(value: float) -> float | None:
    return None if math.isnan(value) else value


def _skipped(question: GoldenQuestion, k: int) -> QuestionResult:
    return QuestionResult(
        id=question.id, category=question.category, status=STATUS_SKIPPED, k=k,
        n_expected=0, n_hits=0, first_relevant_rank=None, recall=None, mrr=None, ndcg=None,
    )  # fmt: skip


def score_question(
    question: GoldenQuestion, retriever: Retriever, k: int
) -> QuestionResult:
    """Run the retriever on one question and score what it returns."""
    if question.should_abstain:
        return _skipped(question, k)

    targets = [(e.pmcid, normalise(e.quote)) for e in question.expected]
    hits = list(retriever(question.question, k))[:k]

    # Which expected quotes does each hit contain?
    contained = []
    for hit in hits:
        text = normalise(hit.text)
        contained.append(
            {
                i
                for i, (pmcid, quote) in enumerate(targets)
                if hit.pmcid == pmcid and quote in text
            }
        )

    # For nDCG and MRR each hit is credited with the first quote not yet covered (or -1).
    covered: set[int] = set()
    credited = []
    for found in contained:
        new = sorted(found - covered)
        credited.append(new[0] if new else -1)
        covered.update(new[:1])

    relevant = set(range(len(targets)))
    # Recall: the hits are already cut to k, so list every quote they contain and score that.
    everything_found = [i for found in contained for i in sorted(found)]
    first = next((rank for rank, found in enumerate(contained, start=1) if found), None)
    return QuestionResult(
        id=question.id, category=question.category, status=STATUS_SCORED, k=k,
        n_expected=len(targets), n_hits=len(hits), first_relevant_rank=first,
        recall=_finite(recall_at_k(everything_found, relevant, max(len(everything_found), 1))),
        mrr=_finite(mrr(credited, relevant)),
        ndcg=_finite(ndcg_at_k(credited, relevant, k)),
    )  # fmt: skip


def evaluate(
    retriever: Retriever, questions: Sequence[GoldenQuestion], k: int = 10
) -> list[QuestionResult]:
    """Score every question, in order."""
    if k < 1:
        raise ValueError(f"k must be at least 1, got {k}")
    return [score_question(q, retriever, k) for q in questions]


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarise(results: Sequence[QuestionResult]) -> list[CategorySummary]:
    """Mean recall, MRR and nDCG per category, in the golden-set order, then an overall row."""
    groups: dict[Category, list[QuestionResult]] = defaultdict(list)
    for result in results:
        groups[result.category].append(result)

    def build(category: Category | None, rows: list[QuestionResult]) -> CategorySummary:
        scored = [r for r in rows if r.status == STATUS_SCORED]

        def mean_of(name: str) -> float | None:
            return _mean([v for r in scored if (v := getattr(r, name)) is not None])

        return CategorySummary(
            category=category, scored=len(scored), skipped=len(rows) - len(scored),
            recall=mean_of("recall"), mrr=mean_of("mrr"), ndcg=mean_of("ndcg"),
        )  # fmt: skip

    summaries = [build(category, rows) for category, rows in groups.items()]
    return [*summaries, build(None, list(results))]


def format_summary(summaries: Sequence[CategorySummary], k: int) -> str:
    """A fixed-width table of the summary."""

    def cell(value: float | None) -> str:
        return "-" if value is None else f"{value:.3f}"

    lines = [
        f"{'category':<14}{'scored':>7}{'skipped':>8}{f'recall@{k}':>11}{'mrr':>8}{f'ndcg@{k}':>10}"
    ]
    for s in summaries:
        name = "ALL" if s.category is None else s.category.value
        lines.append(
            f"{name:<14}{s.scored:>7}{s.skipped:>8}"
            f"{cell(s.recall):>11}{cell(s.mrr):>8}{cell(s.ndcg):>10}"
        )
    return "\n".join(lines)


def write_csv(results: Sequence[QuestionResult], path: Path) -> None:
    """Write one row per question. Missing scores are left blank."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        for r in results:
            row = r.model_dump(mode="json")
            writer.writerow(
                "" if row[column] is None else row[column] for column in CSV_COLUMNS
            )


def default_csv_path(now: datetime | None = None) -> Path:
    """evals/results/retrieval_<UTC time>.csv. The folder is gitignored."""
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    return RESULTS_DIR / f"retrieval_{stamp}.csv"


def run(
    retriever: Retriever,
    questions: Sequence[GoldenQuestion],
    k: int = 10,
    out_path: Path | None = None,
) -> list[QuestionResult]:
    """Evaluate, write the per-question CSV, print the summary and return the results."""
    results = evaluate(retriever, questions, k)
    path = out_path or default_csv_path()
    write_csv(results, path)
    print(format_summary(summarise(results), k))
    print(f"per-question results: {path}")
    return results


def format_comparison(overall: dict[str, CategorySummary], k: int) -> str:
    """One row per retrieval mode with its overall Recall@k, MRR and nDCG@k."""

    def cell(value: float | None) -> str:
        return "-" if value is None else f"{value:.3f}"

    lines = [f"{'mode':<10}{'scored':>7}{f'recall@{k}':>11}{'mrr':>8}{f'ndcg@{k}':>10}"]
    for mode, s in overall.items():
        lines.append(
            f"{mode:<10}{s.scored:>7}{cell(s.recall):>11}{cell(s.mrr):>8}{cell(s.ndcg):>10}"
        )
    return "\n".join(lines)


EXACT_SETTINGS = ("enable_indexscan", "enable_bitmapscan")
HNSW_SETTINGS = ("enable_seqscan",)
HNSW_INDEX = "passages_embedding_hnsw"
_PLAN_SQL = (
    "EXPLAIN SELECT p.passage_id FROM knowledge.passages p "
    "JOIN knowledge.documents d USING (document_id) "
    "ORDER BY p.embedding <=> %s::vector LIMIT 10"
)


@contextmanager
def planner_off(conn: Any, names: Sequence[str]) -> Iterator[None]:
    """Turn the named planner settings off for this session, then back on."""
    for name in names:
        conn.execute("SELECT set_config(%s, 'off', false)", (name,))
    try:
        yield
    finally:
        for name in names:
            conn.execute("SELECT set_config(%s, 'on', false)", (name,))


def exact_scan(conn: Any) -> AbstractContextManager[None]:
    """Index scans off: pgvector does a sequential (exact) scan."""
    return planner_off(conn, EXACT_SETTINGS)


def force_hnsw(conn: Any) -> AbstractContextManager[None]:
    """Sequential scans off: on a small table the planner would otherwise skip HNSW."""
    return planner_off(conn, HNSW_SETTINGS)


def dense_plan_uses_hnsw(conn: Any, dim: int = 1536) -> bool:
    """True if the dense query's plan uses the HNSW index under the current settings."""
    vector = "[" + ",".join(["0.01"] * dim) + "]"
    plan = "\n".join(row[0] for row in conn.execute(_PLAN_SQL, (vector,)).fetchall())
    return HNSW_INDEX in plan


def make_retriever(
    conn: Any, mode: str, embed: Callable[[str], list[float]]
) -> Retriever:
    """A Retriever backed by retrieval.search for one mode."""
    from retrieval.search import search

    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; choose from {MODES}")
    extra: dict[str, Any] = {}
    if _SEARCH_MODE[mode] == "hybrid":
        extra["rerank"] = mode == "hybrid_rerank"

    def retrieve(question: str, k: int) -> list[Hit]:
        def go() -> list[Hit]:
            passages = search(
                conn,
                question,
                mode=_SEARCH_MODE[mode],  # type: ignore[arg-type]
                k=k,
                embed=embed,
                **extra,
            )
            return [Hit(pmcid=p.document_id, text=p.text) for p in passages]

        if mode == "dense_exact":
            with exact_scan(conn):
                return go()
        if mode == "dense":
            with force_hnsw(conn):
                return go()
        return go()

    return retrieve


def p95(values: Sequence[float]) -> float | None:
    """95th percentile by the nearest-rank method (None for no values)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(0.95 * len(ordered)), 1) - 1]


def timed(retriever: Retriever, durations: list[float]) -> Retriever:
    """Wrap a retriever so each call's wall-clock seconds is appended to ``durations``."""

    def wrapper(question: str, k: int) -> Sequence[Hit]:
        start = time.perf_counter()
        try:
            return retriever(question, k)
        finally:
            durations.append(time.perf_counter() - start)

    return wrapper


class Measurement(BaseModel):
    """Scores and latency for one retrieval configuration."""

    mode: str
    overall: CategorySummary
    categories: list[CategorySummary]
    p95_seconds: float | None
    median_seconds: float | None


def measure(
    mode: str, retriever: Retriever, questions: Sequence[GoldenQuestion], k: int
) -> tuple[Measurement, list[QuestionResult]]:
    """Evaluate one mode and time every retriever call (abstain questions are not called)."""
    durations: list[float] = []
    results = evaluate(timed(retriever, durations), questions, k)
    summary = summarise(results)
    ordered = sorted(durations)
    median = ordered[len(ordered) // 2] if ordered else None
    return (
        Measurement(
            mode=mode, overall=summary[-1], categories=summary[:-1],
            p95_seconds=p95(durations), median_seconds=median,
        ),
        results,
    )  # fmt: skip


def format_report(
    measurements: Sequence[Measurement], k: int, embed_p95_seconds: float | None = None
) -> str:
    """Markdown tables: overall scores with p95 latency, then Recall@k by category."""

    def num(value: float | None) -> str:
        return "-" if value is None else f"{value:.3f}"

    def ms(value: float | None) -> str:
        return "-" if value is None else f"{value * 1000:.0f} ms"

    lines = [
        f"| Configuration | Recall@{k} | MRR | nDCG@{k} | p95 latency |",
        "|---|---|---|---|---|",
    ]
    for m in measurements:
        lines.append(
            f"| {MODE_LABELS.get(m.mode, m.mode)} | {num(m.overall.recall)} "
            f"| {num(m.overall.mrr)} | {num(m.overall.ndcg)} | {ms(m.p95_seconds)} |"
        )
    categories = (
        [c.category for c in measurements[0].categories] if measurements else []
    )
    lines += [
        "",
        f"Recall@{k} by question category (scored questions per category in brackets):",
        "",
        "| Category | "
        + " | ".join(MODE_LABELS.get(m.mode, m.mode) for m in measurements)
        + " |",
        "|---|" + "---|" * len(measurements),
    ]
    for i, category in enumerate(categories):
        name = category.value if category is not None else "?"
        first = measurements[0].categories[i]
        cells = " | ".join(num(m.categories[i].recall) for m in measurements)
        lines.append(f"| {name} ({first.scored}) | {cells} |")
    if embed_p95_seconds is not None:
        lines += [
            "",
            (
                f"Query-embedding call p95: {ms(embed_p95_seconds)}. Latencies above use a "
                "warm embedding cache for dense and hybrid; add this for end-to-end time."
            ),
        ]
    return "\n".join(lines)


def cached(embed: Callable[[str], list[float]]) -> Callable[[str], list[float]]:
    """Remember embeddings so dense and hybrid share one call per question."""
    memo: dict[str, list[float]] = {}

    def wrapper(text: str) -> list[float]:
        if text not in memo:
            memo[text] = embed(text)
        return memo[text]

    return wrapper


def main(argv: Sequence[str] | None = None) -> int:
    import psycopg
    from retrieval.embed import Embedder
    from retrieval.migrate import database_url
    from retrieval.search import expand_query

    parser = argparse.ArgumentParser(
        description="Score retrieval modes on the golden set."
    )
    parser.add_argument("--mode", choices=[*MODES, "all"], default="all")
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--golden", type=Path, default=GOLDEN_PATH)
    parser.add_argument("--report", type=Path, help="write the markdown tables here")
    parser.add_argument(
        "--demo", help="print hybrid+rerank top 3 and one rerank latency"
    )
    args = parser.parse_args(argv)

    questions = load_golden(args.golden)
    modes = MODES if args.mode == "all" else (args.mode,)
    embedder = Embedder()
    embed_times: list[float] = []

    def timed_embed(text: str) -> list[float]:
        start = time.perf_counter()
        try:
            return embedder.embed_query(text)
        finally:
            embed_times.append(time.perf_counter() - start)

    embed = cached(timed_embed)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    measurements: list[Measurement] = []
    with psycopg.connect(database_url()) as conn:
        with force_hnsw(conn):
            hnsw_ok = dense_plan_uses_hnsw(conn)
        with exact_scan(conn):
            exact_ok = not dense_plan_uses_hnsw(conn)
        print(
            f"plan check: dense uses HNSW={hnsw_ok}, exact scan avoids HNSW={exact_ok}"
        )
        if not (hnsw_ok and exact_ok):
            raise SystemExit(
                "plan check failed: dense configurations do not use the intended scan"
            )
        # Untimed pass: fills the embedding cache and warms the database, so no timed mode
        # pays for the query-embedding call or a cold start.
        evaluate(make_retriever(conn, "bm25", embed), questions, args.k)
        for question in questions:
            if not question.should_abstain:
                embed(expand_query(conn, question.question))
        for mode in modes:
            m, results = measure(
                mode, make_retriever(conn, mode, embed), questions, args.k
            )
            write_csv(results, default_csv_path().with_name(f"{mode}_{stamp}.csv"))
            measurements.append(m)
        if args.demo:
            demo(conn, args.demo, embed)
    print(format_comparison({m.mode: m.overall for m in measurements}, args.k))
    report = format_report(measurements, args.k, p95(embed_times))
    print(report)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report + "\n", encoding="utf-8", newline="\n")
    return 0


def demo(conn: Any, question: str, embed: Callable[[str], list[float]]) -> None:
    """Print the hybrid + rerank top 3 and the latency of one rerank call."""
    from retrieval.rerank import Reranker, rerank_candidates
    from retrieval.search import search

    pool = search(
        conn, question, mode="hybrid", k=rerank_candidates(), embed=embed, rerank=False
    )
    start = time.perf_counter()
    top = Reranker().rerank(question, pool, 10)
    elapsed = time.perf_counter() - start
    print(f"\nhybrid + rerank top 3 for {question!r} ({len(pool)} candidates):")
    for rank, p in enumerate(top[:3], start=1):
        print(f"{rank}. [{p.document_id}] {p.title} / {p.section} score={p.score:.3f}")
        print(f"   {' '.join(p.text.split())[:200]}")
    print(f"one rerank call ({len(pool)} records): {elapsed * 1000:.0f} ms")


if __name__ == "__main__":
    raise SystemExit(main())
