"""Tests for ingestion.synonyms. Database tests use a throwaway database."""

from pathlib import Path

import psycopg
import pytest
from ingestion.synonyms import (
    DEFAULT_CSV,
    SynonymError,
    SynonymRow,
    load_synonyms,
    read_synonyms,
)


def write_csv(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "s.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_row_normalises_case_and_whitespace() -> None:
    row = SynonymRow(term="  GLP-1   RA ", canonical="GLP-1 Receptor Agonist")
    assert (row.term, row.canonical, row.source) == (
        "glp-1 ra",
        "glp-1 receptor agonist",
        "manual",
    )


def test_row_rejects_blank_and_identical() -> None:
    with pytest.raises(ValueError):
        SynonymRow(term=" ", canonical="x")
    with pytest.raises(ValueError):
        SynonymRow(term="X", canonical="x")


def test_read_valid(tmp_path: Path) -> None:
    rows = read_synonyms(
        write_csv(tmp_path, "term,canonical,source\nWegovy,semaglutide,manual\n\n")
    )
    assert [(r.term, r.canonical) for r in rows] == [("wegovy", "semaglutide")]


@pytest.mark.parametrize(
    "text",
    [
        "a,b,c\nx,y,manual\n",
        "term,canonical,source\nx,y,other\n",
        "term,canonical,source\nx,y\n",
        "term,canonical,source\nx,y,manual\nX,y,manual\n",
        "term,canonical,source\nx,x,manual\n",
    ],
)
def test_read_rejects_bad_files(tmp_path: Path, text: str) -> None:
    with pytest.raises(SynonymError):
        read_synonyms(write_csv(tmp_path, text))


def test_seed_file_has_required_pairs() -> None:
    pairs = {(r.term, r.canonical) for r in read_synonyms(DEFAULT_CSV)}
    for pair in [
        ("wegovy", "semaglutide"),
        ("ozempic", "semaglutide"),
        ("rybelsus", "semaglutide"),
        ("mounjaro", "tirzepatide"),
        ("zepbound", "tirzepatide"),
        ("saxenda", "liraglutide"),
        ("victoza", "liraglutide"),
        ("trulicity", "dulaglutide"),
        ("mace", "major adverse cardiovascular events"),
        ("glp-1 ra", "glp-1 receptor agonist"),
        ("t2d", "type 2 diabetes"),
    ]:
        assert pair in pairs


def count(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM knowledge.synonyms").fetchone()
    assert row is not None
    return int(row[0])


def test_load_is_idempotent(conn: psycopg.Connection) -> None:
    rows = read_synonyms(DEFAULT_CSV)
    first = load_synonyms(conn, rows)
    second = load_synonyms(conn, rows)
    assert first.inserted == len(rows) and first.total == len(rows)
    assert second.inserted == 0 and second.removed == 0
    assert count(conn) == len(rows)


def test_load_removes_stale_manual_but_keeps_mesh(conn: psycopg.Connection) -> None:
    rows = [
        SynonymRow(term="a", canonical="b"),
        SynonymRow(term="c", canonical="d"),
    ]
    load_synonyms(conn, rows)
    conn.execute("INSERT INTO knowledge.synonyms VALUES ('m', 'n', 'mesh')")
    conn.commit()
    report = load_synonyms(conn, rows[:1])
    assert report.removed == 1
    assert report.total == 2
    left = {r[0] for r in conn.execute("SELECT term FROM knowledge.synonyms")}
    assert left == {"a", "m"}


def test_migration_004_creates_indexes(conn: psycopg.Connection) -> None:
    names = {
        r[0]
        for r in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'knowledge'"
        )
    }
    assert {
        "passages_embedding_hnsw",
        "passages_fts_gin",
        "documents_pub_year_idx",
    } <= names
