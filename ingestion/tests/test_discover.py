"""Tests for ingestion.discover. All HTTP is mocked; nothing touches the network."""

import csv
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from ingestion.discover import (
    Candidate,
    discover,
    discover_year,
    fetch_page,
    license_counts,
    main,
    parse_record,
    write_csv,
)


def record(number: int, **changes: Any) -> dict[str, Any]:
    return {
        "pmcid": f"PMC{number}",
        "doi": f"10.1/{number}",
        "title": f"Paper {number}",
        "pubYear": "2024",
        "journalInfo": {"journal": {"title": "A Journal"}},
        "license": "cc by",
        "pubTypeList": {"pubType": ["research-article", "Journal Article"]},
    } | changes


def page(records: list[dict[str, Any]], next_cursor: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"hitCount": 1234, "resultList": {"result": records}}
    if next_cursor is not None:
        body["nextCursorMark"] = next_cursor
    return body


def client_for(
    pages: list[dict[str, Any]], requests: list[httpx.Request] | None = None
) -> httpx.Client:
    remaining = iter(pages)

    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return httpx.Response(200, json=next(remaining))

    return httpx.Client(transport=httpx.MockTransport(handler))


def no_sleep(_: float) -> None:
    pass


def test_parse_record_maps_every_column() -> None:
    assert parse_record(record(1)) == Candidate(
        pmcid="PMC1",
        doi="10.1/1",
        title="Paper 1",
        year="2024",
        journal="A Journal",
        license="cc by",
        pub_types="research-article; Journal Article",
    )


def test_parse_record_missing_optional_fields_are_empty() -> None:
    assert parse_record({"pmcid": "PMC1"}) == Candidate(pmcid="PMC1")


@pytest.mark.parametrize(
    "change", [{"journalInfo": None}, {"journalInfo": {}}, {"pubTypeList": None}]
)
def test_parse_record_tolerates_null_containers(change: dict[str, Any]) -> None:
    assert parse_record(record(1, **change)) is not None


@pytest.mark.parametrize("pmcid", [None, ""])
def test_parse_record_without_pmcid_is_skipped(pmcid: str | None) -> None:
    assert parse_record(record(1, pmcid=pmcid)) is None


def test_request_has_the_exact_query_and_parameters() -> None:
    requests: list[httpx.Request] = []
    discover(
        client_for([page([record(1)], None)], requests), years=[2019], sleep=no_sleep
    )
    (request,) = requests
    assert request.method == "GET"
    assert request.url.host == "www.ebi.ac.uk"
    assert request.url.path == "/europepmc/webservices/rest/search"
    assert dict(request.url.params) == {
        "query": (
            '(semaglutide OR tirzepatide OR liraglutide OR "GLP-1 receptor agonist") '
            "AND OPEN_ACCESS:y AND HAS_FT:y AND PUB_YEAR:2019"
        ),
        "resultType": "core",
        "format": "json",
        "pageSize": "100",
        "cursorMark": "*",
    }


def test_default_run_queries_each_year_from_2015_to_2026() -> None:
    requests: list[httpx.Request] = []
    discover(client_for([page([], None)] * 12, requests), sleep=no_sleep)
    years = [int(r.url.params["query"].rsplit(":", 1)[1]) for r in requests]
    assert years == list(range(2015, 2027))


def test_paging_follows_the_cursor_and_pauses_between_calls_only() -> None:
    requests: list[httpx.Request] = []
    pauses: list[float] = []
    pages = [page([record(1)], "c2"), page([record(2)], "c3"), page([record(3)], None)]
    result = discover_year(client_for(pages, requests), 2024, 35, set(), pauses.append)
    assert [r.url.params["cursorMark"] for r in requests] == ["*", "c2", "c3"]
    assert pauses == [0.5, 0.5]
    assert [c.pmcid for c in result.candidates] == ["PMC1", "PMC2", "PMC3"]
    assert result.hit_count == 1234


def test_pauses_between_years_and_restarts_the_cursor() -> None:
    requests: list[httpx.Request] = []
    pauses: list[float] = []
    pages = [page([record(1), record(2)], "c2"), page([record(3)], None)]
    discover(
        client_for(pages, requests), years=[2015, 2016], per_year=2, sleep=pauses.append
    )
    assert [r.url.params["cursorMark"] for r in requests] == ["*", "*"]
    assert pauses == [0.5]


def test_each_year_is_capped_separately() -> None:
    pages = [
        page([record(1), record(2), record(3)], "c2"),
        page([record(4), record(5), record(6)], "c2"),
    ]
    result = discover(client_for(pages), years=[2015, 2016], per_year=2, sleep=no_sleep)
    assert [c.pmcid for c in result.candidates] == ["PMC1", "PMC2", "PMC4", "PMC5"]
    assert result.hit_count == 2468


@pytest.mark.parametrize(
    "pages",
    [
        [page([record(1)], "c2"), page([], "c3")],
        [page([record(1)], "c2"), page([record(2)], "c2")],
    ],
    ids=["empty-page", "repeated-cursor"],
)
def test_stops_when_there_is_nothing_more(pages: list[dict[str, Any]]) -> None:
    requests: list[httpx.Request] = []
    discover_year(client_for(pages, requests), 2024, 35, set(), no_sleep)
    assert len(requests) == 2


def test_skips_records_without_pmcid_and_drops_duplicates() -> None:
    pages = [
        page([record(1), record(9, pmcid=None)], "c2"),
        page([record(1), record(2)], None),
    ]
    result = discover_year(client_for(pages), 2024, 35, set(), no_sleep)
    assert [c.pmcid for c in result.candidates] == ["PMC1", "PMC2"]


def test_a_paper_from_an_earlier_year_does_not_use_up_the_quota() -> None:
    pages = [page([record(1)], None), page([record(1), record(2)], None)]
    result = discover(client_for(pages), years=[2015, 2016], per_year=1, sleep=no_sleep)
    assert [c.pmcid for c in result.candidates] == ["PMC1", "PMC2"]


def test_response_without_a_result_list_raises() -> None:
    with pytest.raises(KeyError):
        discover(client_for([{"errMsg": "bad query"}]), sleep=no_sleep)


def test_write_csv_header_and_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "out" / "candidates.csv"
    candidate = Candidate(pmcid="PMC1", title='Weight, glucose and "safety" in Zürich')
    write_csv([candidate], path)
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames == [
            "pmcid",
            "doi",
            "title",
            "year",
            "journal",
            "license",
            "pub_types",
        ]
        assert [Candidate.model_validate(row) for row in reader] == [candidate]
    assert list(path.parent.iterdir()) == [path]


def test_write_csv_failure_leaves_the_old_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "candidates.csv"
    path.write_text("previous", encoding="utf-8")

    def fail(_: Candidate) -> dict[str, Any]:
        raise RuntimeError("boom")

    monkeypatch.setattr(Candidate, "model_dump", fail)
    with pytest.raises(RuntimeError):
        write_csv([Candidate(pmcid="PMC1")], path)
    assert path.read_text(encoding="utf-8") == "previous"
    assert list(tmp_path.iterdir()) == [path]


def test_license_counts_are_exact_and_case_insensitive() -> None:
    licenses = ["cc by", "CC BY ", "cc by-nc", "cc0", ""]
    candidates = [
        Candidate(pmcid=f"PMC{i}", license=name) for i, name in enumerate(licenses)
    ]
    assert license_counts(candidates) == {
        "cc by": 2,
        "cc by-nc": 1,
        "cc0": 1,
        "(none)": 1,
    }


def test_main_writes_the_csv_and_prints_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "candidates.csv"
    main(
        ["--out", str(path)],
        client=client_for([page([record(1)], None)] * 12),
        sleep=no_sleep,
    )
    assert path.exists()
    output = capsys.readouterr().out
    assert "Europe PMC hits for the query: 14808" in output
    assert "cc by: 1" in output


def error_handler(status: int) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(status)


@pytest.mark.parametrize("status", [429, 500])
def test_http_error_raises_and_no_csv_is_written(tmp_path: Path, status: int) -> None:
    path = tmp_path / "candidates.csv"
    client = httpx.Client(transport=httpx.MockTransport(error_handler(status)))
    with pytest.raises(httpx.HTTPStatusError):
        main(["--out", str(path)], client=client, sleep=no_sleep)
    assert list(tmp_path.iterdir()) == []


def flaky_client(
    outcomes: list[int | type[httpx.TransportError]], calls: list[int]
) -> httpx.Client:
    """A client that returns each status, or raises each exception type, in turn."""
    remaining = iter(outcomes)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        outcome = next(remaining)
        if isinstance(outcome, int):
            return httpx.Response(outcome, json=page([record(1)], None))
        raise outcome("simulated", request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "failure",
    [429, 500, 503, httpx.ReadTimeout, httpx.ConnectError, httpx.RemoteProtocolError],
)
def test_fetch_page_retries_transient_failures(
    failure: int | type[httpx.TransportError],
) -> None:
    calls: list[int] = []
    pauses: list[float] = []
    body = fetch_page(
        flaky_client([failure, failure, 200], calls), "q", "*", pauses.append
    )
    assert body["hitCount"] == 1234
    assert len(calls) == 3
    assert pauses == [5.0, 15.0]


def test_fetch_page_gives_up_after_three_retries() -> None:
    calls: list[int] = []
    pauses: list[float] = []
    with pytest.raises(httpx.HTTPStatusError):
        fetch_page(flaky_client([503] * 4, calls), "q", "*", pauses.append)
    assert len(calls) == 4
    assert pauses == [5.0, 15.0, 30.0]


def test_fetch_page_reraises_a_persistent_timeout() -> None:
    calls: list[int] = []
    with pytest.raises(httpx.ReadTimeout):
        fetch_page(flaky_client([httpx.ReadTimeout] * 4, calls), "q", "*", no_sleep)
    assert len(calls) == 4


@pytest.mark.parametrize("status", [400, 404])
def test_fetch_page_does_not_retry_client_errors(status: int) -> None:
    calls: list[int] = []
    pauses: list[float] = []
    with pytest.raises(httpx.HTTPStatusError):
        fetch_page(flaky_client([status], calls), "q", "*", pauses.append)
    assert len(calls) == 1
    assert pauses == []
