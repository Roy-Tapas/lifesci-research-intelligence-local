"""Tests for ingestion.pipeline. Database tests use a throwaway database and a fake embedder."""

import hashlib
import json
from pathlib import Path

import psycopg
import pytest
from conftest import FakeEmbedder
from ingestion.manifest import Document, Manifest, StudyType

from ingestion import pipeline


def jats(
    pmcid: str, body: str = "The trial enrolled 100 adults. It ran for 52 weeks."
) -> str:
    return (
        "<article><front><article-meta>"
        f'<article-id pub-id-type="pmcid">{pmcid}</article-id>'
        "<title-group><article-title>A trial</article-title></title-group>"
        "</article-meta></front><body>"
        f"<sec><title>Methods</title><p>{body}</p></sec>"
        "<sec><title>Results</title><p>Weight fell by 10 kg.</p></sec>"
        "</body></article>"
    )


def make_corpus(tmp_path: Path, pmcids: list[str]) -> tuple[Manifest, Path]:
    raw = tmp_path / "raw"
    raw.mkdir()
    checksums = {}
    for pmcid in pmcids:
        data = jats(pmcid).encode()
        (raw / f"{pmcid}.xml").write_bytes(data)
        checksums[f"{pmcid}.xml"] = hashlib.sha256(data).hexdigest()
    (raw / "checksums.json").write_text(json.dumps(checksums))
    manifest = Manifest(
        manifest_version=1,
        created="2026-12-20",  # type: ignore[arg-type]
        selection_rule="test",
        documents=[
            Document(
                pmcid=p,
                doi="10.1/x",
                title="A trial",
                year=2024,
                license="cc by",
                study_type=StudyType.RCT,
            )
            for p in pmcids
        ],
        rejected=[],
    )
    return manifest, raw


def count(conn: psycopg.Connection, table: str) -> int:
    row = conn.execute(f"SELECT count(*) FROM knowledge.{table}").fetchone()
    conn.rollback()
    assert row is not None
    return int(row[0])


def test_vector_literal() -> None:
    assert pipeline.vector_literal([1, 0.5]) == "[1.0,0.5]"


def test_loads_documents_and_passages(conn: psycopg.Connection, tmp_path: Path) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert (report.documents_loaded, report.passages_loaded, report.skipped) == (
        2,
        4,
        0,
    )
    row = conn.execute(
        "SELECT section, section_title, ordinal, token_count, chunk_ver, embed_model, "
        "embedding IS NOT NULL FROM knowledge.passages WHERE document_id='PMC1' "
        "ORDER BY ordinal"
    ).fetchall()
    assert row[0][:6] == ("methods", "Methods", 0, row[0][3], "1", "fake-embed")
    assert row[0][3] > 0 and row[0][6] is True
    assert row[1][:3] == ("results", "Results", 1)
    doc = conn.execute(
        "SELECT pipeline_ver, pub_year, study_type, checksum, version "
        "FROM knowledge.documents WHERE document_id='PMC1'"
    ).fetchone()
    assert doc is not None
    assert doc[0] == "1" and doc[1] == 2024 and doc[2] == "randomised_controlled_trial"
    assert doc[4] == doc[3][:12]


def test_second_run_skips_and_does_not_embed(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    fake = FakeEmbedder()
    report = pipeline.run(manifest, raw, conn, fake)
    assert (report.documents_loaded, report.skipped) == (0, 2)
    assert fake.calls == [] and report.embed_calls == 0
    assert count(conn, "passages") == 4


def test_new_pipeline_version_reloads_and_replaces(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    monkeypatch.setattr(pipeline, "PIPELINE_VER", "2")
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert report.documents_loaded == 1
    assert count(conn, "passages") == 2
    row = conn.execute("SELECT pipeline_ver FROM knowledge.documents").fetchone()
    assert row == ("2",)


def test_new_chunk_version_reloads_without_a_pipeline_bump(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    monkeypatch.setattr(pipeline, "CHUNK_VER", "2")
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert (report.documents_loaded, report.skipped) == (1, 0)
    rows = conn.execute("SELECT DISTINCT chunk_ver FROM knowledge.passages").fetchall()
    assert rows == [("2",)]


def test_new_embed_model_reloads_without_a_pipeline_bump(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    other = FakeEmbedder()
    other.model = "other-embed"
    report = pipeline.run(manifest, raw, conn, other)
    assert (report.documents_loaded, report.skipped) == (1, 0)
    rows = conn.execute(
        "SELECT DISTINCT embed_model FROM knowledge.passages"
    ).fetchall()
    assert rows == [("other-embed",)]


def test_document_without_passages_is_reloaded(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    conn.execute("DELETE FROM knowledge.passages")
    conn.commit()
    assert pipeline.run(manifest, raw, conn, FakeEmbedder()).documents_loaded == 1


def test_checksum_mismatch_is_rejected_and_next_paper_loads(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    (raw / "PMC1.xml").write_text(jats("PMC1", "tampered"))
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert [(r.pmcid, r.stage) for r in report.rejections] == [("PMC1", "checksum")]
    assert report.documents_loaded == 1
    row = conn.execute(
        "SELECT document_id, stage, pipeline_ver FROM knowledge.rejections"
    ).fetchall()
    assert row == [("PMC1", "checksum", "1")]


def test_malformed_xml_is_rejected(conn: psycopg.Connection, tmp_path: Path) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    bad = b"<article><front>"
    (raw / "PMC1.xml").write_bytes(bad)
    (raw / "checksums.json").write_text(
        json.dumps({"PMC1.xml": hashlib.sha256(bad).hexdigest()})
    )
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert [r.stage for r in report.rejections] == ["parse"]
    assert count(conn, "documents") == 0


def test_missing_file_is_rejected(conn: psycopg.Connection, tmp_path: Path) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    (raw / "PMC1.xml").unlink()
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert [r.stage for r in report.rejections] == ["read"]


def test_embedder_failure_leaves_no_partial_rows(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    report = pipeline.run(manifest, raw, conn, FakeEmbedder(fail_on="trial"))
    assert [r.stage for r in report.rejections] == ["embed"]
    assert count(conn, "documents") == 0 and count(conn, "passages") == 0
    assert count(conn, "rejections") == 1
    # A rejected paper is retried on the next run.
    again = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert again.documents_loaded == 1


def test_database_failure_rolls_back_the_paper(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])

    class ShortVectors(FakeEmbedder):
        def embed_documents(self, texts):  # type: ignore[no-untyped-def]
            return [[1.0, 0.0] for _ in texts]  # wrong dimension: the INSERT fails

    report = pipeline.run(manifest, raw, conn, ShortVectors())
    assert [r.stage for r in report.rejections] == ["load"]
    assert count(conn, "documents") == 0 and count(conn, "passages") == 0


def test_embedder_returning_wrong_count_is_rejected(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])

    class Few(FakeEmbedder):
        def embed_documents(self, texts):  # type: ignore[no-untyped-def]
            return super().embed_documents(texts)[:1]

    report = pipeline.run(manifest, raw, conn, Few())
    assert [r.stage for r in report.rejections] == ["embed"]
