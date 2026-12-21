"""Load the corpus into Postgres: verify, parse, chunk, embed and upsert each paper.

Run from the repository root: ``uv run python -m ingestion.pipeline``.

Each paper is one transaction. A paper whose checksum and pipeline version are unchanged is
skipped without being parsed or embedded. A paper that fails is recorded in
``knowledge.rejections`` and the run continues.
"""

import argparse
import hashlib
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import psycopg
from pydantic import BaseModel
from retrieval.embed import Embedder

from ingestion.chunk import Chunk, chunk_article
from ingestion.fetch import (
    CHECKSUMS_NAME,
    DEFAULT_MANIFEST,
    DEFAULT_OUT_DIR,
    FULL_TEXT_URL,
    load_checksums,
)
from ingestion.manifest import Document, Manifest
from ingestion.parse import parse_article

PIPELINE_VER = "1"  # bump when parsing, chunking or embedding settings change
CHUNK_VER = "1"
MAX_PASSAGE_CHARS = 4000  # CHECK on knowledge.passages.text


class DocumentEmbedder(Protocol):
    model: str

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...


class Rejected(BaseModel):
    pmcid: str
    stage: str
    reason: str


class IngestReport(BaseModel):
    documents_loaded: int = 0
    passages_loaded: int = 0
    skipped: int = 0
    rejections: list[Rejected] = []
    embed_calls: int = 0
    seconds: float = 0.0


class _Rejection(Exception):
    def __init__(self, stage: str, reason: str) -> None:
        super().__init__(reason)
        self.stage = stage
        self.reason = reason


def vector_literal(vector: Sequence[float]) -> str:
    """pgvector text form, cast with ``::vector`` in SQL."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def is_unchanged(
    conn: psycopg.Connection, pmcid: str, checksum: str, embed_model: str
) -> bool:
    """True if the paper is loaded with this file, pipeline, chunking and embedding model."""
    row = conn.execute(
        "SELECT d.checksum, d.pipeline_ver, count(p.passage_id), "
        "count(*) FILTER (WHERE p.chunk_ver = %s AND p.embed_model = %s "
        "AND p.embedding IS NOT NULL) "
        "FROM knowledge.documents d "
        "LEFT JOIN knowledge.passages p USING (document_id) "
        "WHERE d.document_id = %s GROUP BY d.document_id",
        (CHUNK_VER, embed_model, pmcid),
    ).fetchone()
    conn.rollback()
    return (
        row is not None
        and row[0] == checksum
        and row[1] == PIPELINE_VER
        and row[2] > 0
        and row[2] == row[3]
    )


def record_rejection(
    conn: psycopg.Connection,
    pmcid: str,
    raw_uri: str,
    checksum: str | None,
    stage: str,
    reason: str,
) -> None:
    conn.rollback()
    conn.execute(
        "INSERT INTO knowledge.rejections "
        "(document_id, raw_uri, checksum, stage, reason, pipeline_ver) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (pmcid, raw_uri, checksum, stage, reason[:2000], PIPELINE_VER),
    )
    conn.commit()


def write_document(
    conn: psycopg.Connection,
    document: Document,
    raw_uri: str,
    checksum: str,
    chunks: Sequence[Chunk],
    vectors: Sequence[Sequence[float]],
    embed_model: str,
) -> None:
    """Replace one paper's rows in a single transaction."""
    with conn.transaction():
        conn.execute(
            "DELETE FROM knowledge.documents WHERE document_id = %s", (document.pmcid,)
        )
        conn.execute(
            "INSERT INTO knowledge.documents (document_id, version, doi, title, journal, "
            "pub_year, study_type, license, source_url, raw_uri, checksum, pipeline_ver) "
            "VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s, %s, %s, %s)",
            (
                document.pmcid,
                checksum[:12],
                document.doi,
                document.title,
                document.year,
                document.study_type.value,
                document.license,
                FULL_TEXT_URL.format(pmcid=document.pmcid),
                raw_uri,
                checksum,
                PIPELINE_VER,
            ),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO knowledge.passages (document_id, section, section_title, "
                "ordinal, text, token_count, embedding, embed_model, chunk_ver) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s, %s)",
                [
                    (
                        c.pmcid,
                        c.section_name,
                        c.section_title,
                        c.chunk_index,
                        c.text,
                        max(1, c.approx_tokens),
                        vector_literal(v),
                        embed_model,
                        CHUNK_VER,
                    )
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )


def load_document(
    conn: psycopg.Connection,
    document: Document,
    raw_dir: Path,
    checksums: dict[str, str],
    embedder: DocumentEmbedder,
    report: IngestReport,
) -> None:
    """Load one paper, or skip it. Raises ``_Rejection`` for a paper that cannot be loaded."""
    path = raw_dir / f"{document.pmcid}.xml"
    try:
        data = path.read_bytes()
    except OSError as error:
        raise _Rejection("read", f"{type(error).__name__}: {error}") from error
    checksum = hashlib.sha256(data).hexdigest()
    expected = checksums.get(path.name)
    if expected != checksum:
        raise _Rejection(
            "checksum", f"file {checksum[:12]} does not match recorded {expected}"
        )
    if is_unchanged(conn, document.pmcid, checksum, embedder.model):
        report.skipped += 1
        return
    try:
        article = parse_article(path)
    except Exception as error:
        raise _Rejection("parse", f"{type(error).__name__}: {error}") from error
    if article.pmcid != document.pmcid:
        raise _Rejection("parse", f"file holds {article.pmcid}")
    chunks = chunk_article(article)
    if not chunks:
        raise _Rejection("chunk", "no text chunks")
    too_long = [c.chunk_index for c in chunks if len(c.text) > MAX_PASSAGE_CHARS]
    if too_long:
        raise _Rejection("chunk", f"chunks over {MAX_PASSAGE_CHARS} chars: {too_long}")
    try:
        report.embed_calls += 1
        vectors = embedder.embed_documents([c.text for c in chunks])
        if len(vectors) != len(chunks):
            raise ValueError(f"expected {len(chunks)} vectors, got {len(vectors)}")
    except Exception as error:
        raise _Rejection("embed", f"{type(error).__name__}: {error}") from error
    try:
        write_document(
            conn,
            document,
            str(raw_dir / path.name),
            checksum,
            chunks,
            vectors,
            embedder.model,
        )
    except psycopg.Error as error:
        raise _Rejection("load", f"{type(error).__name__}: {error}") from error
    report.documents_loaded += 1
    report.passages_loaded += len(chunks)


def run(
    manifest: Manifest,
    raw_dir: Path,
    conn: psycopg.Connection,
    embedder: DocumentEmbedder,
) -> IngestReport:
    """Ingest every manifest document. A failed paper is recorded and the run continues."""
    started = time.monotonic()
    report = IngestReport()
    checksums = load_checksums(raw_dir / CHECKSUMS_NAME)
    for document in manifest.documents:
        try:
            load_document(conn, document, raw_dir, checksums, embedder, report)
        except _Rejection as rejection:
            report.rejections.append(
                Rejected(
                    pmcid=document.pmcid,
                    stage=rejection.stage,
                    reason=rejection.reason,
                )
            )
            record_rejection(
                conn,
                document.pmcid,
                str(raw_dir / f"{document.pmcid}.xml"),
                checksums.get(f"{document.pmcid}.xml"),
                rejection.stage,
                rejection.reason,
            )
    report.seconds = time.monotonic() - started
    return report


class ModelEmbedder:
    """Adds the ``model`` name to retrieval's Embedder, to satisfy DocumentEmbedder."""

    def __init__(self, inner: Embedder) -> None:
        self._inner = inner
        self.model = inner.settings.model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._inner.embed_documents(texts)


def main(argv: Sequence[str] | None = None) -> int:
    from retrieval.migrate import database_url, load_migrations, migrate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    manifest = Manifest.model_validate_json(args.manifest.read_bytes())
    with psycopg.connect(database_url()) as conn:
        migrate(conn, load_migrations())
        report = run(manifest, args.raw_dir, conn, ModelEmbedder(Embedder()))

    print(f"Documents loaded: {report.documents_loaded}")
    print(f"Passages loaded: {report.passages_loaded}")
    print(f"Skipped (unchanged): {report.skipped}")
    print(f"Embedding calls: {report.embed_calls}")
    print(f"Rejections: {len(report.rejections)}")
    for r in report.rejections:
        print(f"  {r.pmcid} [{r.stage}]: {r.reason}")
    print(f"Time taken: {report.seconds:.1f}s")
    return 1 if report.rejections else 0


if __name__ == "__main__":
    raise SystemExit(main())
