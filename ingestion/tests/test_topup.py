"""Tests for ingestion.topup. All HTTP is mocked; nothing touches the network."""

from pathlib import Path
from typing import Any

import httpx
import pytest
from ingestion.discover import Candidate, write_csv
from ingestion.topup import (
    Search,
    is_eligible,
    main,
    read_csv,
    run_search,
    searches,
    top_up,
)


def raw(number: int, license: str = "cc by") -> dict[str, Any]:
    return {"pmcid": f"PMC{number}", "license": license}


def page(
    records: list[dict[str, Any]], next_cursor: str | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"hitCount": len(records), "resultList": {"result": records}}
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


SEARCH = Search(label="test", query="q", limit=2)


def test_searches_cover_every_year_and_programme() -> None:
    labels = [s.label for s in searches()]
    assert labels == [f"RCT {y}" for y in range(2015, 2027)] + [
        "LEADER",
        "SUSTAIN",
        "STEP",
        "SURPASS",
        "SELECT",
    ]


def test_every_search_filters_on_open_licences() -> None:
    for search in searches():
        assert '(LICENSE:"CC BY" OR LICENSE:"CC0")' in search.query
        assert "OPEN_ACCESS:y AND HAS_FT:y" in search.query


@pytest.mark.parametrize(
    ("license", "eligible"),
    [
        ("cc by", True),
        ("CC0", True),
        ("cc by-nc", False),
        ("cc by-nc-nd", False),
        ("", False),
    ],
)
def test_is_eligible(license: str, eligible: bool) -> None:
    assert is_eligible(Candidate(pmcid="PMC1", license=license)) is eligible


def test_is_eligible_requires_a_pmcid() -> None:
    assert not is_eligible(Candidate(pmcid="", license="cc by"))


def test_run_search_applies_the_licence_check_to_the_response() -> None:
    client = client_for([page([raw(1, "cc by-nc"), raw(2), raw(3, "")])])
    assert [c.pmcid for c in run_search(client, SEARCH, set(), no_sleep)] == ["PMC2"]


def test_run_search_pages_past_excluded_rows_up_to_the_limit() -> None:
    requests: list[httpx.Request] = []
    pauses: list[float] = []
    pages = [page([raw(1), raw(2)], "c2"), page([raw(3), raw(4), raw(5)], "c3")]
    found = run_search(
        client_for(pages, requests), SEARCH, {"PMC1", "PMC2"}, pauses.append
    )
    assert [c.pmcid for c in found] == ["PMC3", "PMC4"]
    assert [r.url.params["cursorMark"] for r in requests] == ["*", "c2"]
    assert pauses == [0.5]


@pytest.mark.parametrize(
    "pages",
    [[page([], "c2")], [page([raw(1)], "*")], [page([raw(1)])]],
    ids=["empty-page", "repeated-cursor", "no-cursor"],
)
def test_run_search_stops_when_there_is_nothing_more(
    pages: list[dict[str, Any]],
) -> None:
    requests: list[httpx.Request] = []
    run_search(client_for(pages, requests), SEARCH, set(), no_sleep)
    assert len(requests) == 1


def test_read_csv_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.csv"
    rows = [
        Candidate(pmcid="PMC1", title="a, b"),
        Candidate(pmcid="PMC2", license="cc0"),
    ]
    write_csv(rows, path)
    assert read_csv(path) == rows


def test_top_up_appends_without_duplicates_and_keeps_existing_rows() -> None:
    existing = [Candidate(pmcid="PMC1", license="cc by-nc", title="kept as is")]
    count = len(searches())
    pages = [page([raw(1), raw(2)]), page([raw(2), raw(3)]), *[page([])] * (count - 2)]
    pauses: list[float] = []
    candidates, added = top_up(client_for(pages), existing, pauses.append)
    assert candidates[0] == existing[0]
    assert [c.pmcid for c in candidates] == ["PMC1", "PMC2", "PMC3"]
    assert (added["RCT 2015"], added["RCT 2016"], added["SELECT"]) == (1, 1, 0)
    assert pauses == [0.5] * (count - 1)


def test_main_appends_to_the_csv(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "c.csv"
    write_csv([Candidate(pmcid="PMC1")], path)
    pages = [page([raw(2)]), *[page([])] * (len(searches()) - 1)]
    main(["--csv", str(path)], client=client_for(pages), sleep=no_sleep)
    assert [c.pmcid for c in read_csv(path)] == ["PMC1", "PMC2"]
    assert "1 before, 2 after" in capsys.readouterr().out


def test_main_leaves_the_csv_untouched_if_a_search_fails(tmp_path: Path) -> None:
    path = tmp_path / "c.csv"
    write_csv([Candidate(pmcid="PMC1")], path)
    before = path.read_bytes()
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(400)))
    with pytest.raises(httpx.HTTPStatusError):
        main(["--csv", str(path)], client=client, sleep=no_sleep)
    assert path.read_bytes() == before
