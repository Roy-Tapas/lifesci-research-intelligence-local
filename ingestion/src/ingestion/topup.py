"""Append openly licensed RCTs and landmark-trial papers to the candidates CSV.

Run from the repository root, after ingestion.discover: ``uv run python -m ingestion.topup``.
"""

import argparse
import csv
import time
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from ingestion.discover import (
    DEFAULT_OUT,
    PAUSE_SECONDS,
    TIMEOUT_SECONDS,
    USER_AGENT,
    YEARS,
    Candidate,
    fetch_page,
    parse_record,
    write_csv,
)

ELIGIBLE_LICENSES = frozenset({"cc by", "cc0"})
BASE_FILTERS = 'OPEN_ACCESS:y AND HAS_FT:y AND (LICENSE:"CC BY" OR LICENSE:"CC0")'
DRUGS_IN_TITLE = (
    "(TITLE:semaglutide OR TITLE:tirzepatide OR TITLE:liraglutide "
    'OR TITLE:"GLP-1 receptor agonist")'
)
RCTS_PER_YEAR = 10
PER_PROGRAMME = 30
PROGRAMMES = {
    "LEADER": "liraglutide",
    "SUSTAIN": "semaglutide",
    "STEP": "semaglutide",
    "SURPASS": "tirzepatide",
    "SELECT": "semaglutide",
}


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    query: str
    limit: int


def searches() -> list[Search]:
    """The top-up searches: RCTs for each year, then one per landmark programme."""
    rcts = [
        Search(
            label=f"RCT {year}",
            query=(
                f'{DRUGS_IN_TITLE} AND PUB_TYPE:"Randomized Controlled Trial" '
                f"AND {BASE_FILTERS} AND PUB_YEAR:{year}"
            ),
            limit=RCTS_PER_YEAR,
        )
        for year in YEARS
    ]
    programmes = [
        Search(
            label=name,
            query=(
                f'TITLE:"{name}" AND {drug} AND {BASE_FILTERS} '
                f"AND PUB_YEAR:[{YEARS[0]} TO {YEARS[-1]}]"
            ),
            limit=PER_PROGRAMME,
        )
        for name, drug in PROGRAMMES.items()
    ]
    return rcts + programmes


def is_eligible(candidate: Candidate) -> bool:
    """True if the candidate has a PMCID and a licence that the corpus accepts."""
    return (
        bool(candidate.pmcid) and candidate.license.strip().lower() in ELIGIBLE_LICENSES
    )


def run_search(
    client: httpx.Client,
    search: Search,
    exclude: Collection[str],
    sleep: Callable[[float], None],
) -> list[Candidate]:
    """Collect up to search.limit eligible candidates whose PMCIDs are not in exclude."""
    found: dict[str, Candidate] = {}
    cursor = "*"
    while True:
        body = fetch_page(client, search.query, cursor, sleep)
        results = body["resultList"]["result"]
        for raw in results:
            candidate = parse_record(raw)
            if candidate and is_eligible(candidate) and candidate.pmcid not in exclude:
                found.setdefault(candidate.pmcid, candidate)
        next_cursor = body.get("nextCursorMark")
        if (
            not results
            or not next_cursor
            or next_cursor == cursor
            or len(found) >= search.limit
        ):
            return list(found.values())[: search.limit]
        cursor = next_cursor
        sleep(PAUSE_SECONDS)


def read_csv(path: Path) -> list[Candidate]:
    """Read a candidates CSV written by ingestion.discover."""
    with path.open(encoding="utf-8", newline="") as file:
        return [Candidate.model_validate(row) for row in csv.DictReader(file)]


def top_up(
    client: httpx.Client,
    existing: Sequence[Candidate],
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[Candidate], dict[str, int]]:
    """Run every search. Return existing plus new candidates, and new rows per search."""
    candidates = list(existing)
    seen = {c.pmcid for c in existing}
    added: dict[str, int] = {}
    for index, search in enumerate(searches()):
        if index:
            sleep(PAUSE_SECONDS)
        new = run_search(client, search, seen, sleep)
        candidates.extend(new)
        seen.update(c.pmcid for c in new)
        added[search.label] = len(new)
    return candidates, added


def main(
    argv: Sequence[str] | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    existing = read_csv(args.csv)
    with client or httpx.Client(
        timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}
    ) as http:
        candidates, added = top_up(http, existing, sleep)
    write_csv(candidates, args.csv)

    for label, count in added.items():
        print(f"  {label}: {count} new")
    print(f"Rows in {args.csv}: {len(existing)} before, {len(candidates)} after")


if __name__ == "__main__":
    main()
