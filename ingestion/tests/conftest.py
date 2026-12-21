"""Shared fixtures: a throwaway migrated database and a fake embedder (no paid calls)."""

import math
import uuid
from collections.abc import Iterator, Sequence

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from retrieval import migrate as m

DIM = 1536


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail_on = fail_on

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail_on and any(self.fail_on in t for t in texts):
            raise RuntimeError("embedding service down")
        vectors = []
        for i, _ in enumerate(texts):
            v = [0.0] * DIM
            v[i % DIM] = 1.0
            vectors.append(v)
        assert math.isclose(sum(x * x for x in vectors[0]), 1.0)
        return vectors


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"ingest_test_{uuid.uuid4().hex[:12]}"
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
