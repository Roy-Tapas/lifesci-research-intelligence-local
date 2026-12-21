"""Find candidate open-access papers in Europe PMC and write them to a CSV.

Run from the repository root: ``uv run python -m ingestion.discover``.
"""

import argparse
import csv
import os
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from ingestion.retry import get_with_retry

SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
QUERY = (
    '(semaglutide OR tirzepatide OR liraglutide OR "GLP-1 receptor agonist") '
    "AND OPEN_ACCESS:y AND HAS_FT:y AND PUB_YEAR:{year}"
)
PAGE_SIZE = 100
PAUSE_SECONDS = 0.5
YEARS = tuple(range(2015, 2027))
PER_YEAR = 35
# A page of 100 core results can take 20 seconds or more to start arriving.
TIMEOUT_SECONDS = 120.0
USER_AGENT = "lifesci-research-ingestion/0.1"
DEFAULT_OUT = Path("evals/candidates.csv")


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pmcid: str
    doi: str = ""
    title: str = ""
    year: str = ""
    journal: str = ""
    license: str = ""
    pub_types: str = ""


class Discovery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hit_count: int
    candidates: list[Candidate]


def parse_record(raw: dict[str, Any]) -> Candidate | None:
    """Map one Europe PMC core result to a Candidate, or None if it has no PMCID."""
    pmcid = raw.get("pmcid")
    if not pmcid:
        return None
    journal = (raw.get("journalInfo") or {}).get("journal") or {}
    pub_types = (raw.get("pubTypeList") or {}).get("pubType") or []
    return Candidate(
        pmcid=pmcid,
        doi=raw.get("doi") or "",
        title=raw.get("title") or "",
        year=raw.get("pubYear") or "",
        journal=journal.get("title") or "",
        license=raw.get("license") or "",
        pub_types="; ".join(pub_types),
    )


def fetch_page(
    client: httpx.Client, query: str, cursor: str, sleep: Callable[[float], None]
) -> dict[str, Any]:
    """Fetch one page of results.

    Retries timeouts, dropped connections, 429 and 5xx responses, then raises.
    Other errors raise at once.
    """
    response = get_with_retry(
        client,
        SEARCH_URL,
        sleep=sleep,
        retry_on=(
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ),
        params={
            "query": query,
            "resultType": "core",
            "format": "json",
            "pageSize": PAGE_SIZE,
            "cursorMark": cursor,
        },
    )
    body: dict[str, Any] = response.json()
    return body


def discover_year(
    client: httpx.Client,
    year: int,
    limit: int,
    exclude: set[str],
    sleep: Callable[[float], None],
) -> Discovery:
    """Page through one year's results until limit unique PMCIDs not in exclude are collected.

    Also stops on an empty page or when the cursor does not advance.
    """
    found: dict[str, Candidate] = {}
    cursor = "*"
    while True:
        body = fetch_page(client, QUERY.format(year=year), cursor, sleep)
        # A missing result list is an unexpected response: fail, do not write an empty CSV.
        results = body["resultList"]["result"]
        for raw in results:
            candidate = parse_record(raw)
            if candidate is not None and candidate.pmcid not in exclude:
                found.setdefault(candidate.pmcid, candidate)
        next_cursor = body.get("nextCursorMark")
        if (
            not results
            or not next_cursor
            or next_cursor == cursor
            or len(found) >= limit
        ):
            return Discovery(
                hit_count=body["hitCount"], candidates=list(found.values())[:limit]
            )
        cursor = next_cursor
        sleep(PAUSE_SECONDS)


def discover(
    client: httpx.Client,
    years: Sequence[int] = YEARS,
    per_year: int = PER_YEAR,
    sleep: Callable[[float], None] = time.sleep,
) -> Discovery:
    """Collect up to per_year unique candidates for each publication year.

    A single search over all years fills up with the most recent papers.
    """
    candidates: list[Candidate] = []
    seen: set[str] = set()
    hit_count = 0
    for index, year in enumerate(years):
        if index:
            sleep(PAUSE_SECONDS)
        result = discover_year(client, year, per_year, seen, sleep)
        hit_count += result.hit_count
        candidates.extend(result.candidates)
        seen.update(c.pmcid for c in result.candidates)
    return Discovery(hit_count=hit_count, candidates=candidates)


def write_csv(candidates: Sequence[Candidate], path: Path) -> None:
    """Write candidates to path, replacing it only once the whole file is written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(Candidate.model_fields))
            writer.writeheader()
            writer.writerows(candidate.model_dump() for candidate in candidates)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def license_counts(candidates: Sequence[Candidate]) -> Counter[str]:
    """Count candidates by licence, ignoring case and surrounding whitespace."""
    return Counter(c.license.strip().lower() or "(none)" for c in candidates)


def main(
    argv: Sequence[str] | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    with client or httpx.Client(
        timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}
    ) as http:
        result = discover(http, sleep=sleep)
    write_csv(result.candidates, args.out)

    print(f"Europe PMC hits for the query: {result.hit_count}")
    print(f"Rows written to {args.out}: {len(result.candidates)}")
    for year, count in sorted(Counter(c.year for c in result.candidates).items()):
        print(f"  {year}: {count}")
    for name, count in license_counts(result.candidates).most_common():
        print(f"  {name}: {count}")


if __name__ == "__main__":
    main()
