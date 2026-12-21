"""Download the full-text XML of every paper in the corpus manifest.

Run from the repository root: ``uv run python -m ingestion.fetch``.
"""

import argparse
import hashlib
import json
import os
import random
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, TypeAdapter

from ingestion.discover import PAUSE_SECONDS, TIMEOUT_SECONDS, USER_AGENT
from ingestion.manifest import Manifest
from ingestion.retry import get_with_retry

FULL_TEXT_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
DEFAULT_MANIFEST = Path("evals/corpus_manifest_v1.json")
DEFAULT_OUT_DIR = Path("data/raw")
CHECKSUMS_NAME = "checksums.json"

# Whitespace, the XML declaration and other processing instructions, comments and the DOCTYPE.
PROLOG = re.compile(
    rb"(?:\xef\xbb\xbf)?(?:\s+|<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^\[>]*(?:\[.*?\]\s*)?>)*",
    re.DOTALL,
)
ARTICLE_START = re.compile(rb"<article[\s>]")
SEC_ELEMENT = re.compile(rb"<sec[\s>]")


class FetchReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    downloaded: list[str] = []
    skipped: list[str] = []
    changed_upstream: list[str] = []
    failed: dict[str, str] = {}
    invalid: dict[str, list[str]] = {}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_xml(data: bytes) -> list[str]:
    """Return what is wrong with a downloaded file. An empty list means it looks usable."""
    problems = []
    prolog = PROLOG.match(data)
    if not ARTICLE_START.match(data, prolog.end() if prolog else 0):
        problems.append("does not start with <article")
    if not SEC_ELEMENT.search(data):
        problems.append("no <sec> elements")
    return problems


def write_atomically(path: Path, data: bytes) -> None:
    """Write data to path so that path is either the old file or the complete new one."""
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_checksums(path: Path) -> dict[str, str]:
    """Read checksums.json, or return an empty mapping if it does not exist yet."""
    if not path.exists():
        return {}
    return TypeAdapter(dict[str, str]).validate_json(path.read_bytes())


def save_checksums(checksums: dict[str, str], path: Path) -> None:
    text = json.dumps(checksums, indent=2, sort_keys=True) + "\n"
    write_atomically(path, text.encode("utf-8"))


def describe(error: httpx.HTTPError) -> str:
    """A one-line description of a failed request."""
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return f"{type(error).__name__}: {error}"


def fetch_corpus(
    client: httpx.Client,
    pmcids: Sequence[str],
    out_dir: Path,
    sleep: Callable[[float], None] = time.sleep,
    rand: Callable[[], float] = random.random,
) -> FetchReport:
    """Make sure out_dir holds the XML for each PMCID, and validate every file.

    A file that exists and matches its recorded checksum is not requested again. A failed
    download is recorded in the report and does not stop the others.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    checksums_path = out_dir / CHECKSUMS_NAME
    checksums = load_checksums(checksums_path)
    report = FetchReport()
    requested = False
    for pmcid in pmcids:
        path = out_dir / f"{pmcid}.xml"
        recorded = checksums.get(path.name)
        data = path.read_bytes() if path.exists() else None
        if data is not None and recorded == sha256(data):
            report.skipped.append(pmcid)
        else:
            if requested:
                sleep(PAUSE_SECONDS)
            requested = True
            try:
                url = FULL_TEXT_URL.format(pmcid=pmcid)
                data = get_with_retry(client, url, sleep=sleep, rand=rand).content
            except httpx.HTTPError as error:
                report.failed[pmcid] = describe(error)
                continue
            write_atomically(path, data)
            digest = sha256(data)
            if recorded is not None and recorded != digest:
                report.changed_upstream.append(pmcid)
            checksums[path.name] = digest
            save_checksums(checksums, checksums_path)
            report.downloaded.append(pmcid)
        problems = validate_xml(data)
        if problems:
            report.invalid[pmcid] = problems
    return report


def main(
    argv: Sequence[str] | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    manifest = Manifest.model_validate_json(args.manifest.read_bytes())
    pmcids = [document.pmcid for document in manifest.documents]
    with client or httpx.Client(
        timeout=TIMEOUT_SECONDS,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as http:
        report = fetch_corpus(http, pmcids, args.out_dir, sleep)

    print(f"Documents in manifest: {len(pmcids)}")
    print(f"Downloaded: {len(report.downloaded)}")
    print(f"Skipped (checksum matches): {len(report.skipped)}")
    print(f"Failed to download: {len(report.failed)}")
    for pmcid, reason in report.failed.items():
        print(f"  {pmcid}: {reason}")
    print(f"Changed upstream since last recorded: {len(report.changed_upstream)}")
    for pmcid in report.changed_upstream:
        print(f"  {pmcid}")
    print(f"Files failing validation: {len(report.invalid)}")
    for pmcid, problems in report.invalid.items():
        print(f"  {pmcid}: {'; '.join(problems)}")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
