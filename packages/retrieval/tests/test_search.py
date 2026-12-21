"""Tests for retrieval.search. Database tests use a throwaway database with the real
migrations applied and a fake embedder, and skip if the local database is not reachable.
No paid calls are made."""

import uuid
from collections.abc import Iterator, Sequence

import psycopg
import pytest
from core.tools import Passage
from psycopg import sql
from psycopg.conninfo import make_conninfo
from retrieval import migrate as m
from retrieval import search as s

DIM = 1536


def unit(i: int) -> list[float]:
    vector = [0.0] * DIM
    vector[i] = 1.0
    return vector


# ---- no database needed ----


def test_rrf_agreement_beats_a_single_list_leader() -> None:
    merged = s.rrf([[1, 2, 3], [4, 2, 5]])
    assert next(pid for pid, _ in merged) == 2


def test_rrf_scores_are_reciprocal_ranks() -> None:
    merged = dict(s.rrf([[7, 8], [8]], k=60))
    assert merged[7] == pytest.approx(1 / 61)
    assert merged[8] == pytest.approx(1 / 62 + 1 / 61)


def test_rrf_k_changes_how_much_the_top_rank_matters() -> None:
    lists = [[1, 2], [3, 2]]
    assert dict(s.rrf(lists, k=0))[2] == pytest.approx(1 / 2 + 1 / 2)
    assert dict(s.rrf(lists, k=60))[2] == pytest.approx(1 / 62 + 1 / 62)


def test_rrf_ties_keep_first_seen_order() -> None:
    assert [pid for pid, _ in s.rrf([[5, 6], [6, 5]])] == [5, 6]


def test_rrf_empty_inputs() -> None:
    assert s.rrf([]) == []
    assert s.rrf([[], []]) == []


def test_rrf_counts_a_repeat_inside_one_list_once() -> None:
    assert dict(s.rrf([[1, 1, 2]]))[2] == pytest.approx(1 / 62)


def test_rrf_rejects_negative_k() -> None:
    with pytest.raises(ValueError):
        s.rrf([[1]], k=-1)


def test_or_tsquery_keeps_words_only_and_dedupes() -> None:
    assert s.or_tsquery("Wegovy; DROP -- wegovy 'x' & y") == "wegovy | drop | x | y"
    assert s.or_tsquery("!!!") == ""


def test_check_rejects_bad_limit_and_year() -> None:
    with pytest.raises(ValueError):
        s._check(0, None)
    with pytest.raises(ValueError):
        s._check(5, 20)
    s._check(5, 2020)


# ---- local database ----


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"search_test_{uuid.uuid4().hex[:12]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    connection = psycopg.connect(make_conninfo(url, dbname=name))
    try:
        m.migrate(connection, m.load_migrations())
        yield connection
    finally:
        connection.close()
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


def add_doc(conn: psycopg.Connection, pmcid: str, year: int) -> None:
    conn.execute(
        "INSERT INTO knowledge.documents (document_id, version, title, pub_year, license,"
        " source_url, raw_uri, checksum, pipeline_ver) VALUES (%s, 'v1', %s, %s, 'cc-by',"
        " 'u', 'r', 'c', 'p')",
        (pmcid, f"Title {pmcid}", year),
    )


def add_passage(
    conn: psycopg.Connection, pmcid: str, ordinal: int, text: str, axis: int
) -> int:
    row = conn.execute(
        "INSERT INTO knowledge.passages (document_id, section, ordinal, text, token_count,"
        " embedding, embed_model, chunk_ver) VALUES (%s, 'results', %s, %s, 5, %s::vector,"
        " 'fake', 'c1') RETURNING passage_id",
        (pmcid, ordinal, text, "[" + ",".join(map(str, unit(axis))) + "]"),
    ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture
def corpus(conn: psycopg.Connection) -> dict[str, int]:
    add_doc(conn, "PMC1", 2015)
    add_doc(conn, "PMC2", 2023)
    ids = {
        "old_sema": add_passage(
            conn, "PMC1", 0, "semaglutide lowered cardiovascular events", 0
        ),
        "new_sema": add_passage(
            conn, "PMC2", 0, "semaglutide reduced weight in adults", 1
        ),
        "other": add_passage(
            conn, "PMC2", 1, "statins and cholesterol in older people", 2
        ),
    }
    conn.execute(
        "INSERT INTO knowledge.synonyms (term, canonical, source) VALUES"
        " ('wegovy', 'semaglutide', 'manual'), ('glp-1 ra', 'glp-1 receptor agonist', 'manual')"
    )
    conn.commit()
    return ids


def test_expand_query_appends_canonical_for_whole_word_matches(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    assert s.expand_query(conn, "Wegovy  outcomes") == "wegovy outcomes semaglutide"
    assert s.expand_query(conn, "my wegovyx") == "my wegovyx"
    assert (
        s.expand_query(conn, "GLP-1 RA safety")
        == "glp-1 ra safety glp-1 receptor agonist"
    )
    # A canonical term that is already present is not repeated.
    assert s.expand_query(conn, "wegovy semaglutide") == "wegovy semaglutide"


def test_dense_search_orders_by_cosine_and_scores_similarity(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    result = s.dense_search(conn, unit(1), limit=3)
    assert result[0].passage_id == corpus["new_sema"]
    assert result[0].score == pytest.approx(1.0)
    assert len(result) == 3


def test_dense_search_year_filter_and_limit(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    result = s.dense_search(conn, unit(0), limit=5, year_from=2020)
    assert {c.passage_id for c in result} == {corpus["new_sema"], corpus["other"]}
    assert len(s.dense_search(conn, unit(0), limit=1)) == 1


def test_bm25_search_ranks_matching_passage_first_with_positive_score(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    result = s.bm25_search(conn, "cardiovascular events", limit=3)
    assert result[0].passage_id == corpus["old_sema"]
    assert result[0].score > 0
    scores = [c.score for c in result]
    assert scores == sorted(scores, reverse=True)


def test_bm25_search_year_filter(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    result = s.bm25_search(conn, "semaglutide", limit=5, year_from=2020)
    assert [c.passage_id for c in result] == [corpus["new_sema"]]


def test_fts_search_matches_any_word_and_filters_year(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    result = s.fts_search(conn, "cardiovascular weight", limit=5)
    assert {c.passage_id for c in result} == {corpus["old_sema"], corpus["new_sema"]}
    only_new = s.fts_search(conn, "cardiovascular weight", limit=5, year_from=2020)
    assert [c.passage_id for c in only_new] == [corpus["new_sema"]]
    assert s.fts_search(conn, "!!!") == []


def test_pg_textsearch_available_and_fallback(
    conn: psycopg.Connection,
    corpus: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert s.pg_textsearch_available(conn) is True
    monkeypatch.setattr(s, "pg_textsearch_available", lambda _c: False)
    result = s.lexical_search(conn, "cardiovascular", limit=3)
    assert [c.passage_id for c in result] == [corpus["old_sema"]]


def test_hybrid_search_returns_passages_and_expands_synonyms_for_both_branches(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    seen: list[str] = []

    def fake_embed(text: str) -> list[float]:
        seen.append(text)
        return unit(1)

    result = s.hybrid_search(conn, "Wegovy weight", k=2, embed=fake_embed)
    assert seen == ["wegovy weight semaglutide"]  # the embedder got the expanded text
    assert len(result) == 2
    assert all(isinstance(p, Passage) for p in result)
    top = result[0]
    assert top.passage_id == corpus["new_sema"]  # first in both branches
    assert (top.document_id, top.section, top.year) == ("PMC2", "results", 2023)
    assert top.title == "Title PMC2" and "weight" in top.text
    assert result[0].score > result[1].score


def test_hybrid_bm25_branch_sees_the_canonical_term(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    # "wegovy" appears in no passage; only the appended "semaglutide" can match by BM25.
    result = s.search(conn, "wegovy", mode="bm25", k=5, embed=lambda _t: unit(2))
    assert {p.passage_id for p in result} == {corpus["old_sema"], corpus["new_sema"]}


def test_search_modes_and_year_filter_and_k(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    dense = s.search(conn, "anything", mode="dense", k=2, embed=lambda _t: unit(0))
    assert dense[0].passage_id == corpus["old_sema"] and len(dense) == 2
    hybrid = s.hybrid_search(
        conn, "semaglutide", k=10, year_from=2020, embed=lambda _t: unit(0)
    )
    assert {p.document_id for p in hybrid} == {"PMC2"}


def test_search_rejects_empty_question_and_bad_k(conn: psycopg.Connection) -> None:
    with pytest.raises(ValueError):
        s.search(conn, "   ", embed=lambda _t: unit(0))
    with pytest.raises(ValueError):
        s.search(conn, "query", k=0, embed=lambda _t: unit(0))


def test_load_passages_keeps_order_and_skips_missing(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    pairs = [(corpus["other"], 0.5), (999_999, 0.4), (corpus["old_sema"], 0.3)]
    loaded = s.load_passages(conn, pairs)
    assert [p.passage_id for p in loaded] == [corpus["other"], corpus["old_sema"]]
    assert s.load_passages(conn, []) == []


def test_existing_passages_returns_provenance_and_skips_missing(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    found = s.existing_passages(conn, [corpus["other"], 999_999])
    assert found == {corpus["other"]: ("PMC2", "results")}
    assert s.existing_passages(conn, []) == {}


def test_hybrid_rerank_on_passes_candidates_and_keeps_ranker_order(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    calls: list[tuple[str, list[int], int]] = []

    def fake_reranker(q: str, passages: Sequence[Passage], top_n: int) -> list[Passage]:
        calls.append((q, [p.passage_id for p in passages], top_n))
        return list(reversed(passages))[:top_n]

    result = s.hybrid_search(
        conn, "Wegovy weight", k=1, embed=lambda _t: unit(1),
        rerank=True, candidates=3, reranker=fake_reranker,
    )  # fmt: skip
    assert len(calls) == 1
    question, ids, top_n = calls[0]
    assert question == "Wegovy weight" and top_n == 1 and len(ids) == 3
    assert [p.passage_id for p in result] == [ids[-1]]


def test_hybrid_rerank_off_never_calls_the_reranker(
    conn: psycopg.Connection, corpus: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RERANK", raising=False)

    def boom(q: str, passages: Sequence[Passage], top_n: int) -> list[Passage]:
        raise AssertionError("reranker must not run")

    result = s.hybrid_search(
        conn, "semaglutide", k=2, embed=lambda _t: unit(0), reranker=boom
    )
    assert len(result) == 2


def test_hybrid_rerank_reads_env_and_dense_ignores_it(
    conn: psycopg.Connection, corpus: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RERANK", "on")
    monkeypatch.setenv("RERANK_CANDIDATES", "2")
    seen: list[int] = []

    def fake(q: str, passages: Sequence[Passage], top_n: int) -> list[Passage]:
        seen.append(len(passages))
        return list(passages)[:top_n]

    s.hybrid_search(conn, "semaglutide", k=5, embed=lambda _t: unit(0), reranker=fake)
    assert seen and seen[0] <= 4  # at most 2 per branch, merged
    s.search(conn, "x", mode="dense", k=2, embed=lambda _t: unit(0), reranker=fake)
    assert len(seen) == 1


def test_hybrid_rerank_rejects_bad_candidates(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    with pytest.raises(ValueError):
        s.hybrid_search(
            conn, "semaglutide", embed=lambda _t: unit(0), rerank=True, candidates=0
        )
