"""Tests for retrieval.store and the search filters. Database tests use a throwaway database
with the real migrations and skip if the local database is not reachable."""

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from core.tools import SearchFilters
from psycopg import sql
from psycopg.conninfo import make_conninfo
from retrieval import migrate as m
from retrieval import search as s
from retrieval import store

DIM = 1536


def unit(i: int) -> str:
    vector = [0.0] * DIM
    vector[i] = 1.0
    return "[" + ",".join(map(str, vector)) + "]"


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"store_test_{uuid.uuid4().hex[:12]}"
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


def add_doc(
    conn: psycopg.Connection, pmcid: str, year: int, study_type: str | None = None
) -> None:
    conn.execute(
        "INSERT INTO knowledge.documents (document_id, version, title, pub_year, study_type,"
        " license, source_url, raw_uri, checksum, pipeline_ver, doi, journal)"
        " VALUES (%s, 'v1', %s, %s, %s, 'cc-by', 'u', 'r', 'c', 'p', %s, 'J Test')",
        (pmcid, f"Title {pmcid}", year, study_type, f"10.1/{pmcid}"),
    )


def add_passage(
    conn: psycopg.Connection,
    pmcid: str,
    ordinal: int,
    text: str,
    axis: int | None = None,
    section: str = "results",
) -> int:
    row = conn.execute(
        "INSERT INTO knowledge.passages (document_id, section, ordinal, text, token_count,"
        " embedding, embed_model, chunk_ver) VALUES (%s, %s, %s, %s, 5, %s::vector, %s, 'c1')"
        " RETURNING passage_id",
        (
            pmcid,
            section,
            ordinal,
            text,
            None if axis is None else unit(axis),
            None if axis is None else "fake",
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


def fake_embed(axis: int) -> s.Embed:
    vector = [0.0] * DIM
    vector[axis] = 1.0
    return lambda _text: vector


# ---- metadata and citation ----


def test_get_article_metadata(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    meta = store.get_article_metadata(conn, "PMC1")
    assert meta is not None
    assert (meta.pmcid, meta.year, meta.doi, meta.journal) == (
        "PMC1",
        2020,
        "10.1/PMC1",
        "J Test",
    )
    assert (meta.version, meta.license, meta.title) == ("v1", "cc-by", "Title PMC1")


def test_get_article_metadata_missing(conn: psycopg.Connection) -> None:
    assert store.get_article_metadata(conn, "PMC404") is None


def test_check_citation_existing_and_missing(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    pid = add_passage(conn, "PMC1", 0, "text", section="methods")
    found = store.check_citation(conn, pid)
    assert (found.exists, found.document_id, found.section, found.license) == (
        True,
        "PMC1",
        "methods",
        "cc-by",
    )
    missing = store.check_citation(conn, pid + 1000)
    assert missing.exists is False and missing.document_id is None


# ---- sections and paging ----


def test_section_returns_whole_passages_in_order_and_flags_truncation(
    conn: psycopg.Connection,
) -> None:
    add_doc(conn, "PMC1", 2020)
    ids = [add_passage(conn, "PMC1", i, chr(97 + i) * 3000) for i in range(5)]
    add_passage(conn, "PMC1", 0, "other section", section="methods")
    first = store.get_article_section(conn, "PMC1", "results", 8000)
    assert first is not None
    assert [p.passage_id for p in first.passages] == ids[:2]
    assert first.truncated is True
    assert sum(len(p.text) for p in first.passages) <= 8000


def test_section_paging_covers_every_passage_once(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    ids = [add_passage(conn, "PMC1", i, "x" * 3000) for i in range(7)]
    seen: list[int] = []
    cursor: int | None = None
    for _ in range(10):
        page = store.get_article_section(conn, "PMC1", "results", 4000, cursor)
        assert page is not None
        seen += [p.passage_id for p in page.passages]
        last_truncated = page.truncated
        if not last_truncated:
            break
        cursor = page.passages[-1].passage_id
    assert seen == ids
    assert last_truncated is False


def test_section_last_page_after_final_passage_is_empty(
    conn: psycopg.Connection,
) -> None:
    add_doc(conn, "PMC1", 2020)
    ids = [add_passage(conn, "PMC1", i, "short") for i in range(2)]
    page = store.get_article_section(conn, "PMC1", "results", 4000, ids[-1])
    assert page is not None and page.passages == [] and page.truncated is False


def test_section_start_after_must_be_in_section(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    add_passage(conn, "PMC1", 0, "a")
    other = add_passage(conn, "PMC1", 0, "b", section="methods")
    with pytest.raises(store.StoreError):
        store.get_article_section(conn, "PMC1", "results", 4000, other)


def test_section_missing_returns_none(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    assert store.get_article_section(conn, "PMC1", "results") is None
    assert store.get_article_section(conn, "PMC9", "results") is None


def test_section_name_ignores_case(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    add_passage(conn, "PMC1", 0, "a")
    found = store.get_article_section(conn, "PMC1", "Results")
    assert found is not None and len(found.passages) == 1


# ---- related ----


def test_related_ranks_by_embedding_and_excludes_self(conn: psycopg.Connection) -> None:
    for pmcid in ("PMC1", "PMC2", "PMC3", "PMC4"):
        add_doc(conn, pmcid, 2020)
    add_passage(conn, "PMC1", 0, "a", 0)
    add_passage(conn, "PMC2", 0, "b", 0)  # same direction as PMC1
    add_passage(conn, "PMC3", 0, "c", 1)
    add_passage(conn, "PMC4", 0, "d", 2)
    related = store.get_related_articles(conn, "PMC1", 2)
    assert related is not None
    assert related[0].pmcid == "PMC2"
    assert len(related) == 2 and "PMC1" not in [a.pmcid for a in related]


def test_related_missing_article_and_no_embeddings(conn: psycopg.Connection) -> None:
    add_doc(conn, "PMC1", 2020)
    add_passage(conn, "PMC1", 0, "a")  # not embedded
    assert store.get_related_articles(conn, "PMC404") is None
    assert store.get_related_articles(conn, "PMC1") == []


def test_related_rejects_bad_limit(conn: psycopg.Connection) -> None:
    with pytest.raises(ValueError):
        store.get_related_articles(conn, "PMC1", 0)


# ---- search filters ----


@pytest.fixture
def corpus(conn: psycopg.Connection) -> dict[str, int]:
    add_doc(conn, "PMC1", 2015, "rct")
    add_doc(conn, "PMC2", 2023, "meta-analysis")
    return {
        "old": add_passage(conn, "PMC1", 0, "semaglutide lowered events", 0, "results"),
        "new_results": add_passage(
            conn, "PMC2", 0, "semaglutide reduced weight", 0, "results"
        ),
        "new_methods": add_passage(
            conn, "PMC2", 1, "semaglutide dosing method", 0, "methods"
        ),
    }


def ids_of(found: list[s.Scored]) -> set[int]:
    return {c.passage_id for c in found}


def test_filter_clause_empty_and_combined() -> None:
    assert s._filter_clause(None, None) == ("", [])
    where, params = s._filter_clause(
        2010,
        SearchFilters(
            year_from=2015, year_to=2020, study_types=["RCT"], sections=["Results"]
        ),
    )
    assert where.startswith("WHERE ") and where.count("%s") == len(params) == 4
    assert params[0] == 2015  # the later year_from wins
    assert params[2] == ["rct"] and params[3] == ["results"]


def test_year_to_and_year_from_in_dense_and_lexical(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    vector = [1.0] + [0.0] * (DIM - 1)
    only_old = SearchFilters(year_to=2016)
    only_new = SearchFilters(year_from=2020)
    assert ids_of(s.dense_search(conn, vector, 10, filters=only_old)) == {corpus["old"]}
    assert corpus["old"] not in ids_of(
        s.dense_search(conn, vector, 10, filters=only_new)
    )
    assert ids_of(s.lexical_search(conn, "semaglutide", 10, filters=only_old)) == {
        corpus["old"]
    }
    assert corpus["old"] not in ids_of(
        s.fts_search(conn, "semaglutide", 10, filters=only_new)
    )


def test_study_type_and_section_filters(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    vector = [1.0] + [0.0] * (DIM - 1)
    rct = SearchFilters(study_types=["RCT"])
    assert ids_of(s.dense_search(conn, vector, 10, filters=rct)) == {corpus["old"]}
    methods = SearchFilters(sections=["methods"])
    assert ids_of(s.dense_search(conn, vector, 10, filters=methods)) == {
        corpus["new_methods"]
    }
    assert ids_of(s.fts_search(conn, "semaglutide", 10, filters=methods)) == {
        corpus["new_methods"]
    }


def test_hybrid_search_passes_filters_through(
    conn: psycopg.Connection, corpus: dict[str, int]
) -> None:
    found = s.hybrid_search(
        conn,
        "semaglutide",
        5,
        embed=fake_embed(0),
        rerank=False,
        filters=SearchFilters(year_to=2016),
    )
    assert [p.passage_id for p in found] == [corpus["old"]]
