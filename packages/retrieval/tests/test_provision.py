"""Tests for retrieval.provision. The database test uses a throwaway role name."""

import uuid
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql
from retrieval import migrate as m
from retrieval import provision as p


def test_mcp_database_url_swaps_credentials_and_keeps_the_rest() -> None:
    url = p.mcp_database_url(
        "postgresql://owner:secret@localhost:5432/lifesci?sslmode=disable", "pw"
    )
    parts = urlsplit(url)
    assert (parts.username, parts.password) == ("lifesci_mcp", "pw")
    assert (parts.hostname, parts.port, parts.path, parts.query) == (
        "localhost",
        5432,
        "/lifesci",
        "sslmode=disable",
    )


def test_mcp_database_url_without_port_and_with_special_characters() -> None:
    url = p.mcp_database_url("postgresql://o:s@db/x", "a/b@c")
    parts = urlsplit(url)
    assert parts.port is None and parts.hostname == "db"
    assert parts.password == "a%2Fb%40c"


def test_append_env_adds_newline_and_keeps_existing_content(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_bytes(b"A=1")
    p.append_env(env, {"B": "2", "C": "3"})
    assert env.read_bytes() == b"A=1\nB=2\nC=3\n"


def test_append_env_creates_file_and_ignores_empty(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    p.append_env(env, {})
    assert not env.exists()
    p.append_env(env, {"A": "1"})
    assert env.read_text() == "A=1\n"


def test_provision_skips_everything_already_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_DATABASE_URL", "x")
    monkeypatch.setenv("MCP_TOKEN", "y")
    env = tmp_path / ".env"
    assert p.provision("postgresql://unused", env) == []
    assert not env.exists()


def test_provision_writes_token_without_touching_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_DATABASE_URL", "x")
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    env = tmp_path / ".env"
    assert p.provision("postgresql://unused", env) == ["MCP_TOKEN"]
    key, _, value = env.read_text().strip().partition("=")
    assert key == "MCP_TOKEN" and len(value) == 48


def test_set_role_password_allows_login() -> None:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    role = f"prov_test_{uuid.uuid4().hex[:8]}"
    admin.autocommit = True
    admin.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    try:
        p.set_role_password(admin, "it's-a-pw", role)
        row = admin.execute(
            "SELECT rolpassword IS NOT NULL FROM pg_authid WHERE rolname = %s", (role,)
        ).fetchone()
        assert row == (True,)
    except psycopg.errors.InsufficientPrivilege:
        pytest.skip("cannot read pg_authid")
    finally:
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
        admin.close()
