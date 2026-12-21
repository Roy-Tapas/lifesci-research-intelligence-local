"""Tests for ingestion.fetch. All HTTP is mocked; files go to a temp directory."""

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path

import httpx
import pytest
from ingestion.fetch import (
    describe,
    fetch_corpus,
    load_checksums,
    main,
    save_checksums,
    sha256,
    validate_xml,
    write_atomically,
)
from ingestion.manifest import Document, Manifest, StudyType, write_manifest

GOOD = b'\n<!DOCTYPE article\n  PUBLIC "-//NLM//DTD JATS//EN" "jats.dtd">\n<article a="b"><sec>x</sec></article>'


def client_for(
    responses: Mapping[str, bytes | int], requested: list[str] | None = None
) -> httpx.Client:
    """A client that serves bytes, or an error status, per PMCID."""

    def handler(request: httpx.Request) -> httpx.Response:
        prefix, pmcid, endpoint = request.url.path.rsplit("/", 2)
        assert (prefix, endpoint) == ("/europepmc/webservices/rest", "fullTextXML")
        if requested is not None:
            requested.append(pmcid)
        answer = responses[pmcid]
        if isinstance(answer, int):
            return httpx.Response(answer)
        return httpx.Response(200, content=answer)

    return httpx.Client(transport=httpx.MockTransport(handler))


def no_sleep(_: float) -> None:
    pass


@pytest.mark.parametrize(
    "data",
    [
        GOOD,
        b"<article><sec>x</sec></article>",
        b'<?xml version="1.0"?>\n<!-- note -->\n<article><sec id="s1">x</sec></article>',
        b'\xef\xbb\xbf<?xml version="1.0"?><!DOCTYPE article [<!ENTITY a "b">]><article><sec>x</sec>',
    ],
    ids=["doctype", "bare", "declaration-and-comment", "bom-and-internal-subset"],
)
def test_valid_files(data: bytes) -> None:
    assert validate_xml(data) == []


@pytest.mark.parametrize(
    ("data", "problems"),
    [
        (
            b"<html><body>Error</body></html>",
            ["does not start with <article", "no <sec> elements"],
        ),
        (b"<articles><sec>x</sec></articles>", ["does not start with <article"]),
        (
            b"<wrapper><article><sec>x</sec></article></wrapper>",
            ["does not start with <article"],
        ),
        (b"<article><body><p>x</p></body></article>", ["no <sec> elements"]),
        (b"<article><section>x</section><sec-meta/></article>", ["no <sec> elements"]),
        (b"", ["does not start with <article", "no <sec> elements"]),
    ],
    ids=["html", "articles", "nested-article", "no-sec", "lookalike-tags", "empty"],
)
def test_invalid_files(data: bytes, problems: list[str]) -> None:
    assert validate_xml(data) == problems


def test_sha256() -> None:
    assert (
        sha256(b"abc")
        == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_write_atomically_leaves_the_old_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"old")

    def fail(*_: object) -> None:
        raise OSError("boom")

    monkeypatch.setattr("ingestion.fetch.os.replace", fail)
    with pytest.raises(OSError):
        write_atomically(path, b"new")
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]


def test_checksums_round_trip_sorted(tmp_path: Path) -> None:
    path = tmp_path / "checksums.json"
    assert load_checksums(path) == {}
    save_checksums({"b.xml": "2", "a.xml": "1"}, path)
    assert list(json.loads(path.read_text())) == ["a.xml", "b.xml"]
    assert load_checksums(path) == {"a.xml": "1", "b.xml": "2"}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            httpx.HTTPStatusError(
                "x",
                request=httpx.Request("GET", "https://t"),
                response=httpx.Response(404),
            ),
            "HTTP 404",
        ),
        (httpx.ReadTimeout("too slow"), "ReadTimeout: too slow"),
    ],
)
def test_describe(error: httpx.HTTPError, expected: str) -> None:
    assert describe(error) == expected


def test_downloads_exact_bytes_and_records_checksums(tmp_path: Path) -> None:
    report = fetch_corpus(client_for({"PMC1": GOOD}), ["PMC1"], tmp_path, no_sleep)
    assert report.downloaded == ["PMC1"]
    assert (tmp_path / "PMC1.xml").read_bytes() == GOOD
    assert load_checksums(tmp_path / "checksums.json") == {"PMC1.xml": sha256(GOOD)}


def test_skips_a_file_with_a_matching_checksum(tmp_path: Path) -> None:
    fetch_corpus(client_for({"PMC1": GOOD}), ["PMC1"], tmp_path, no_sleep)
    requested: list[str] = []
    report = fetch_corpus(client_for({}, requested), ["PMC1"], tmp_path, no_sleep)
    assert report.skipped == ["PMC1"]
    assert requested == []


@pytest.mark.parametrize("damage", ["modified", "deleted", "unrecorded"])
def test_downloads_again_if_the_file_cannot_be_trusted(
    tmp_path: Path, damage: str
) -> None:
    fetch_corpus(client_for({"PMC1": GOOD}), ["PMC1"], tmp_path, no_sleep)
    path = tmp_path / "PMC1.xml"
    if damage == "modified":
        path.write_bytes(GOOD[:20])
    elif damage == "deleted":
        path.unlink()
    else:
        (tmp_path / "checksums.json").unlink()
    report = fetch_corpus(client_for({"PMC1": GOOD}), ["PMC1"], tmp_path, no_sleep)
    assert report.downloaded == ["PMC1"]
    assert report.changed_upstream == []
    assert path.read_bytes() == GOOD


def test_reports_a_file_that_changed_upstream(tmp_path: Path) -> None:
    fetch_corpus(client_for({"PMC1": GOOD}), ["PMC1"], tmp_path, no_sleep)
    (tmp_path / "PMC1.xml").unlink()
    revised = b"<article><sec>revised</sec></article>"
    report = fetch_corpus(client_for({"PMC1": revised}), ["PMC1"], tmp_path, no_sleep)
    assert report.changed_upstream == ["PMC1"]
    assert load_checksums(tmp_path / "checksums.json") == {"PMC1.xml": sha256(revised)}


def test_a_failure_does_not_stop_the_others(tmp_path: Path) -> None:
    client = client_for({"PMC1": GOOD, "PMC2": 404, "PMC3": GOOD})
    report = fetch_corpus(client, ["PMC1", "PMC2", "PMC3"], tmp_path, no_sleep)
    assert report.downloaded == ["PMC1", "PMC3"]
    assert report.failed == {"PMC2": "HTTP 404"}
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "PMC1.xml",
        "PMC3.xml",
        "checksums.json",
    ]


def test_a_dropped_connection_is_a_failure_without_a_retry(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.RemoteProtocolError("disconnected", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = fetch_corpus(client, ["PMC1"], tmp_path, no_sleep)
    assert report.failed == {"PMC1": "RemoteProtocolError: disconnected"}
    assert len(calls) == 1


def test_retries_are_jittered(tmp_path: Path) -> None:
    statuses = iter([503, 200])
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(next(statuses), content=GOOD)
        )
    )
    pauses: list[float] = []
    fetch_corpus(client, ["PMC1"], tmp_path, pauses.append, rand=lambda: 0.75)
    assert pauses == [6.25]


def test_pauses_between_requests_only(tmp_path: Path) -> None:
    fetch_corpus(client_for({"PMC2": GOOD}), ["PMC2"], tmp_path, no_sleep)
    pauses: list[float] = []
    client = client_for({"PMC1": GOOD, "PMC3": GOOD, "PMC4": GOOD})
    fetch_corpus(client, ["PMC1", "PMC2", "PMC3", "PMC4"], tmp_path, pauses.append)
    assert pauses == [0.5, 0.5]


def test_invalid_files_are_kept_and_reported_even_when_skipped(tmp_path: Path) -> None:
    body = b"<article><body>no sections</body></article>"
    first = fetch_corpus(client_for({"PMC1": body}), ["PMC1"], tmp_path, no_sleep)
    second = fetch_corpus(client_for({}), ["PMC1"], tmp_path, no_sleep)
    assert first.invalid == second.invalid == {"PMC1": ["no <sec> elements"]}
    assert second.skipped == ["PMC1"]


@pytest.mark.parametrize(("answer", "exit_code"), [(GOOD, 0), (404, 1)])
def test_main_exit_code(tmp_path: Path, answer: bytes | int, exit_code: int) -> None:
    manifest = Manifest(
        manifest_version=1,
        created=date(2026, 12, 15),
        selection_rule="test",
        documents=[
            Document(
                pmcid="PMC1",
                doi="",
                title="t",
                year=2020,
                license="cc by",
                study_type=StudyType.RCT,
            )
        ],
        rejected=[],
    )
    manifest_path = tmp_path / "manifest.json"
    write_manifest(manifest, manifest_path)
    argv = ["--manifest", str(manifest_path), "--out-dir", str(tmp_path / "raw")]
    assert main(argv, client=client_for({"PMC1": answer}), sleep=no_sleep) == exit_code
