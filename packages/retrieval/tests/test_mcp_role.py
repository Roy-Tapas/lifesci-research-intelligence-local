"""The MCP database role (migration 005) can read knowledge and nothing else. Database tests
use a throwaway database; they act as the role with SET ROLE, so no password is needed."""

import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors, sql
from psycopg.conninfo import make_conninfo
from retrieval import migrate as m

APP_TABLES = ["users", "sessions", "runs", "messages", "summaries"]


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"role_test_{uuid.uuid4().hex[:12]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    connection = psycopg.connect(make_conninfo(url, dbname=name))
    try:
        m.migrate(connection, m.load_migrations())
        connection.execute(
            "INSERT INTO knowledge.documents (document_id, version, title, license, source_url,"
            " raw_uri, checksum, pipeline_ver) VALUES ('PMC1', 'v1', 't', 'cc-by', 'u', 'r', 'c', 'p')"
        )
        connection.execute(
            "INSERT INTO knowledge.passages (document_id, section, ordinal, text, token_count,"
            " chunk_ver) VALUES ('PMC1', 'results', 0, 'semaglutide', 3, 'c1')"
        )
        connection.commit()
        yield connection
    finally:
        connection.close()
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


@pytest.fixture
def as_mcp(conn: psycopg.Connection) -> psycopg.Connection:
    row = conn.execute(
        "SELECT rolsuper OR pg_has_role('lifesci_mcp', 'MEMBER') FROM pg_roles"
        " WHERE rolname = current_user"
    ).fetchone()
    if not row or not row[0]:
        pytest.skip("test user cannot SET ROLE lifesci_mcp")
    conn.execute("SET ROLE lifesci_mcp")
    return conn


def test_role_is_not_privileged(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolcanlogin FROM pg_roles"
        " WHERE rolname = 'lifesci_mcp'"
    ).fetchone()
    assert row == (False, False, False, True)


def test_migration_can_run_twice_on_one_server(conn: psycopg.Connection) -> None:
    # The role already exists from the fixture's migration; running the file again is fine.
    body = next(x for x in m.load_migrations() if x.name == "005_mcp_role.sql").sql
    conn.execute(body.encode())  # type: ignore[call-overload]
    conn.commit()


def test_can_read_knowledge(as_mcp: psycopg.Connection) -> None:
    for table in ("documents", "passages", "synonyms", "rejections"):
        as_mcp.execute(
            sql.SQL("SELECT count(*) FROM knowledge.{}").format(sql.Identifier(table))
        )
    row = as_mcp.execute("SELECT text FROM knowledge.passages").fetchone()
    assert row == ("semaglutide",)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO knowledge.synonyms (term, canonical, source) VALUES ('a', 'b', 'manual')",
        "UPDATE knowledge.documents SET title = 'x'",
        "DELETE FROM knowledge.passages",
        "TRUNCATE knowledge.passages CASCADE",
        "CREATE TABLE knowledge.extra (x int)",
        "DROP TABLE knowledge.synonyms",
        "CREATE TABLE public.extra (x int)",
    ],
)
def test_cannot_write_knowledge(as_mcp: psycopg.Connection, statement: str) -> None:
    with pytest.raises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)):
        as_mcp.execute(statement)  # type: ignore[call-overload]


@pytest.mark.parametrize("table", APP_TABLES)
def test_cannot_read_app(as_mcp: psycopg.Connection, table: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        as_mcp.execute(sql.SQL("SELECT * FROM app.{}").format(sql.Identifier(table)))


def test_cannot_write_app(as_mcp: psycopg.Connection) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        as_mcp.execute("INSERT INTO app.users (user_id, email) VALUES ('u', 'e')")


def test_new_knowledge_tables_are_readable_but_not_writable(
    conn: psycopg.Connection,
) -> None:
    conn.execute("CREATE TABLE knowledge.later (x int)")
    conn.commit()
    conn.execute("SET ROLE lifesci_mcp")
    conn.execute("SELECT * FROM knowledge.later")
    with pytest.raises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)):
        conn.execute("INSERT INTO knowledge.later VALUES (1)")


def test_search_operators_work_as_the_role(as_mcp: psycopg.Connection) -> None:
    # The vector and BM25 operators live in public; the role needs to use them.
    as_mcp.execute("SELECT '[1,2]'::vector <=> '[1,2]'::vector")
    as_mcp.execute(
        "SELECT passage_id FROM knowledge.passages WHERE fts @@ to_tsquery('semaglutide')"
    )


def test_real_login_with_provisioned_url() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    url = os.environ.get("MCP_DATABASE_URL")
    if not url:
        pytest.skip("MCP_DATABASE_URL is not set")
    try:
        login = psycopg.connect(url, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"cannot log in as the MCP role: {type(exc).__name__}")
    with login:
        assert login.execute("SELECT current_user").fetchone() == ("lifesci_mcp",)
        login.execute("SELECT count(*) FROM knowledge.documents")
        with pytest.raises(errors.InsufficientPrivilege):
            login.execute("SELECT * FROM app.users")
        login.rollback()
        with pytest.raises(
            (errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)
        ):
            login.execute("DELETE FROM knowledge.documents")
