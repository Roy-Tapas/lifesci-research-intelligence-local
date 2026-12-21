"""Load db/seed/synonyms.csv into knowledge.synonyms.

Run from the repository root: ``uv run python -m ingestion.synonyms``.

Terms and canonical names are stored lower-case with single spaces, so lookups should
lower-case the query term. The CSV is the source of truth for ``manual`` rows: a manual row
missing from the file is deleted. Rows from other sources (``mesh``) are never touched.
Loading is idempotent.
"""

import argparse
import csv
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import psycopg
from pydantic import BaseModel, field_validator, model_validator

DEFAULT_CSV = Path(__file__).resolve().parents[3] / "db" / "seed" / "synonyms.csv"
HEADER = ["term", "canonical", "source"]


class SynonymError(ValueError):
    """The synonym file is malformed."""


class SynonymRow(BaseModel):
    term: str
    canonical: str
    source: Literal["manual", "mesh"] = "manual"

    @field_validator("term", "canonical")
    @classmethod
    def _normalise(cls, value: str) -> str:
        value = " ".join(value.split()).lower()
        if not value:
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _differs(self) -> "SynonymRow":
        if self.term == self.canonical:
            raise ValueError(f"term equals canonical: {self.term!r}")
        return self


class SynonymReport(BaseModel):
    inserted: int = 0
    removed: int = 0
    total: int = 0


def read_synonyms(path: Path) -> list[SynonymRow]:
    """Parse and validate the CSV. Raises ``SynonymError`` on a bad header, row or duplicate."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header != HEADER:
            raise SynonymError(f"header must be {HEADER}, got {header}")
        rows: list[SynonymRow] = []
        seen: set[tuple[str, str, str]] = set()
        for number, fields in enumerate(reader, start=2):
            if not any(f.strip() for f in fields):
                continue
            if len(fields) != len(HEADER):
                raise SynonymError(
                    f"line {number}: expected 3 fields, got {len(fields)}"
                )
            try:
                row = SynonymRow(term=fields[0], canonical=fields[1], source=fields[2])  # type: ignore[arg-type]
            except ValueError as error:
                raise SynonymError(f"line {number}: {error}") from error
            key = (row.term, row.canonical, row.source)
            if key in seen:
                raise SynonymError(f"line {number}: duplicate {key}")
            seen.add(key)
            rows.append(row)
    return rows


def load_synonyms(
    conn: psycopg.Connection, rows: Sequence[SynonymRow]
) -> SynonymReport:
    """Make the manual rows match ``rows`` in one transaction."""
    report = SynonymReport()
    with conn.transaction():
        for row in rows:
            cur = conn.execute(
                "INSERT INTO knowledge.synonyms (term, canonical, source) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (row.term, row.canonical, row.source),
            )
            report.inserted += cur.rowcount
        wanted = [(r.term, r.canonical) for r in rows if r.source == "manual"]
        existing = conn.execute(
            "SELECT term, canonical FROM knowledge.synonyms WHERE source = 'manual'"
        ).fetchall()
        for term, canonical in set(existing) - set(wanted):
            conn.execute(
                "DELETE FROM knowledge.synonyms "
                "WHERE term = %s AND canonical = %s AND source = 'manual'",
                (term, canonical),
            )
            report.removed += 1
        row_count = conn.execute("SELECT count(*) FROM knowledge.synonyms").fetchone()
        report.total = row_count[0] if row_count else 0
    return report


def main(argv: Sequence[str] | None = None) -> int:
    from retrieval.migrate import database_url, load_migrations, migrate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    args = parser.parse_args(argv)
    rows = read_synonyms(args.csv)
    with psycopg.connect(database_url()) as conn:
        migrate(conn, load_migrations())
        report = load_synonyms(conn, rows)
    print(f"Inserted: {report.inserted}")
    print(f"Removed: {report.removed}")
    print(f"Rows in knowledge.synonyms: {report.total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
