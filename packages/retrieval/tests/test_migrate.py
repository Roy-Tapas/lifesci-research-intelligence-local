"""Tests for retrieval.migrate. Database tests use a throwaway database and skip if
the local compose database is not reachable."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from retrieval import migrate as m


def write(directory: Path, name: str, body: str) -> None:
    (directory / name).write_text(body, encoding="utf-8")


# ---- no database needed ----


def test_checksum_is_sha256_hex_and_stable() -> None:
    assert m.checksum_of(b"abc") == m.checksum_of(b"abc")
    assert m.checksum_of(b"abc") != m.checksum_of(b"abd")
    assert len(m.checksum_of(b"")) == 64


def test_checksum_ignores_line_endings() -> None:
    assert m.checksum_of(b"a\r\nb\r\n") == m.checksum_of(b"a\nb\n")
    assert m.checksum_of(b"a\rb") == m.checksum_of(b"a\nb")
    assert m.checksum_of(b"a\nb") != m.checksum_of(b"a b")


def test_load_migrations_checksum_same_for_crlf_file(tmp_path: Path) -> None:
    (tmp_path / "001_a.sql").write_bytes(b"select 1;\r\nselect 2;\r\n")
    (tmp_path / "002_b.sql").write_bytes(b"select 1;\nselect 2;\n")
    first, second = m.load_migrations(tmp_path)
    assert first.checksum == second.checksum


def test_load_migrations_sorted_by_filename(tmp_path: Path) -> None:
    write(tmp_path, "010_b.sql", "select 2;")
    write(tmp_path, "002_a.sql", "select 1;")
    (tmp_path / "notes.txt").write_text("ignored")
    loaded = m.load_migrations(tmp_path)
    assert [x.name for x in loaded] == ["002_a.sql", "010_b.sql"]
    assert loaded[0].checksum == m.checksum_of(b"select 1;")


def test_real_migrations_are_present_and_unwrapped() -> None:
    loaded = {x.name: x.sql for x in m.load_migrations()}
    assert {"001_init.sql", "002_bm25.sql"} <= loaded.keys()
    for name, text in loaded.items():
        code = [
            ln.strip().upper() for ln in text.splitlines() if not ln.startswith("--")
        ]
        assert "BEGIN;" not in code and "COMMIT;" not in code, name


def test_database_url_missing_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "load_dotenv", lambda: False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        m.database_url()


def test_database_url_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "load_dotenv", lambda: False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/d")
    assert m.database_url() == "postgresql://u:p@h/d"


# ---- local database ----


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"migrate_test_{uuid.uuid4().hex[:12]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    connection = psycopg.connect(make_conninfo(url, dbname=name))
    try:
        yield connection
    finally:
        connection.close()
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


def recorded(conn: psycopg.Connection) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, checksum FROM schema_migrations ORDER BY name"
    ).fetchall()
    conn.commit()
    return [(r[0], r[1]) for r in rows]


def test_applies_in_order_and_records_checksums(conn: psycopg.Connection) -> None:
    migrations = [
        m.Migration(name="001_a.sql", sql="CREATE TABLE a (x int);", checksum="c1"),
        m.Migration(
            name="002_b.sql", sql="CREATE TABLE b (y int REFERENCES a);", checksum="c2"
        ),
    ]
    # b references a without a unique key on it would fail; use a PK-free check instead.
    migrations[1] = m.Migration(
        name="002_b.sql", sql="INSERT INTO a VALUES (1);", checksum="c2"
    )
    result = m.migrate(conn, migrations)
    assert result.applied == ["001_a.sql", "002_b.sql"]
    assert recorded(conn) == [("001_a.sql", "c1"), ("002_b.sql", "c2")]


def test_second_run_skips_everything(conn: psycopg.Connection) -> None:
    migrations = [
        m.Migration(name="001_a.sql", sql="INSERT INTO t VALUES (1);", checksum="c1")
    ]
    conn.execute("CREATE TABLE t (x int)")
    conn.commit()
    assert m.migrate(conn, migrations).applied == ["001_a.sql"]
    again = m.migrate(conn, migrations)
    assert again.applied == [] and again.skipped == ["001_a.sql"]
    assert conn.execute("SELECT count(*) FROM t").fetchone() == (1,)


def test_changed_checksum_fails_and_applies_nothing_new(
    conn: psycopg.Connection,
) -> None:
    first = m.Migration(name="001_a.sql", sql="CREATE TABLE a (x int);", checksum="c1")
    m.migrate(conn, [first])
    changed = first.model_copy(update={"checksum": "different"})
    later = m.Migration(name="002_b.sql", sql="CREATE TABLE b (y int);", checksum="c2")
    with pytest.raises(m.MigrationChecksumError, match="001_a.sql"):
        m.migrate(conn, [changed, later])
    assert [n for n, _ in recorded(conn)] == ["001_a.sql"]
    assert conn.execute("SELECT to_regclass('b')").fetchone() == (None,)


def test_failing_file_rolls_back_completely(conn: psycopg.Connection) -> None:
    bad = m.Migration(
        name="001_bad.sql", sql="CREATE TABLE ok (x int); SELECT 1/0;", checksum="c1"
    )
    with pytest.raises(psycopg.errors.DivisionByZero):
        m.migrate(conn, [bad])
    assert recorded(conn) == []
    assert conn.execute("SELECT to_regclass('ok')").fetchone() == (None,)


def test_real_migrations_apply_and_bm25_index_exists(conn: psycopg.Connection) -> None:
    result = m.migrate(conn, m.load_migrations())
    assert result.applied[:2] == ["001_init.sql", "002_bm25.sql"]
    row = conn.execute(
        "SELECT 1 FROM pg_indexes WHERE indexname = 'passages_text_bm25'"
    ).fetchone()
    assert row is not None
    assert m.migrate(conn, m.load_migrations()).applied == []
