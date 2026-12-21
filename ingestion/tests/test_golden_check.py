"""Tests for ingestion.golden_check."""

import json
from pathlib import Path

import psycopg
from conftest import FakeEmbedder
from test_pipeline import make_corpus

from ingestion import golden_check, pipeline


def write_golden(path: Path, quotes: list[tuple[str, str]]) -> None:
    lines = [
        json.dumps({"id": f"q-{i:02d}", "expected": [{"pmcid": p, "quote": q}]})
        for i, (p, q) in enumerate(quotes)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_check_quotes_finds_and_misses(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    golden = tmp_path / "g.jsonl"
    write_golden(
        golden,
        [
            ("PMC1", "Weight fell by 10 kg."),
            ("PMC1", "The trial enrolled  100 adults."),  # whitespace differs
            ("PMC1", "This sentence is not in the paper."),
            ("PMC2", "Weight fell by 10 kg."),  # right text, wrong paper
        ],
    )
    results = golden_check.check_quotes(conn, golden)
    assert [r.found for r in results] == [True, True, False, False]
