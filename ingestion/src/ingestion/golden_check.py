"""Check that every golden_v1 quote is found in knowledge.passages for its paper.

Run from the repository root: ``uv run python -m ingestion.golden_check``.
"""

import json
from collections.abc import Sequence
from pathlib import Path

import psycopg
from pydantic import BaseModel

from ingestion.parse import normalise_text

DEFAULT_GOLDEN = Path("evals/golden_v1.jsonl")


class QuoteResult(BaseModel):
    question_id: str
    pmcid: str
    quote: str
    found: bool


def check_quotes(conn: psycopg.Connection, golden: Path) -> list[QuoteResult]:
    """One result per expected quote; whitespace is normalised on both sides."""
    texts: dict[str, str] = {}
    results: list[QuoteResult] = []
    for line in golden.read_text(encoding="utf-8").splitlines():
        question = json.loads(line)
        for expected in question["expected"]:
            pmcid = expected["pmcid"]
            if pmcid not in texts:
                rows = conn.execute(
                    "SELECT text FROM knowledge.passages WHERE document_id = %s",
                    (pmcid,),
                ).fetchall()
                texts[pmcid] = "\n".join(normalise_text(r[0]) for r in rows)
            quote = expected["quote"]
            results.append(
                QuoteResult(
                    question_id=question["id"],
                    pmcid=pmcid,
                    quote=quote,
                    found=normalise_text(quote) in texts[pmcid],
                )
            )
    conn.rollback()
    return results


def main(argv: Sequence[str] | None = None) -> int:
    from retrieval.migrate import database_url

    path = Path(argv[0]) if argv else DEFAULT_GOLDEN
    with psycopg.connect(database_url()) as conn:
        results = check_quotes(conn, path)
    missing = [r for r in results if not r.found]
    print(f"Quotes checked: {len(results)}")
    print(f"Found: {len(results) - len(missing)}")
    print(f"Missing: {len(missing)}")
    for r in missing:
        print(f"  {r.question_id} {r.pmcid}: {r.quote[:90]}")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
