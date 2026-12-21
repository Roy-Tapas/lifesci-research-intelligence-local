"""Tests for ingestion.manifest."""

from collections.abc import Mapping
from datetime import date
from pathlib import Path

import pytest
from ingestion.discover import Candidate
from ingestion.manifest import (
    Manifest,
    StudyType,
    build_manifest,
    rejection_reason,
    write_manifest,
)


def paper(number: int, license: str = "cc by", pub_types: str = "") -> Candidate:
    return Candidate(
        pmcid=f"PMC{number}",
        doi=f"10.1/{number}",
        title=f"Paper {number}",
        year="2020",
        license=license,
        pub_types=pub_types,
    )


CANDIDATES = [paper(1), paper(2, "cc0"), paper(3, "cc by-nc"), paper(4, "")]


def build(
    selection: Mapping[str, StudyType],
    reasons: Mapping[str, str] | None = None,
    candidates: list[Candidate] = CANDIDATES,
) -> Manifest:
    return build_manifest(
        candidates,
        selection,
        version=1,
        created=date(2026, 12, 15),
        selection_rule="test",
        reasons=reasons,
    )


def test_every_candidate_is_either_a_document_or_a_rejection() -> None:
    manifest = build({"PMC1": StudyType.RCT})
    assert [d.pmcid for d in manifest.documents] == ["PMC1"]
    assert [r.pmcid for r in manifest.rejected] == ["PMC2", "PMC3", "PMC4"]


def test_document_fields() -> None:
    (document,) = build({"PMC2": StudyType.SAFETY}).documents
    assert document.model_dump(mode="json") == {
        "pmcid": "PMC2",
        "doi": "10.1/2",
        "title": "Paper 2",
        "year": 2020,
        "license": "cc0",
        "study_type": "safety_adverse_event",
        "license_spot_checked": False,
    }


def test_documents_are_grouped_by_study_type() -> None:
    manifest = build({"PMC1": StudyType.MECHANISM, "PMC2": StudyType.RCT})
    assert [d.pmcid for d in manifest.documents] == ["PMC2", "PMC1"]


@pytest.mark.parametrize("pmcid", ["PMC3", "PMC4"])
def test_selecting_a_paper_without_an_open_license_fails(pmcid: str) -> None:
    with pytest.raises(ValueError, match="without an accepted license"):
        build({pmcid: StudyType.RCT})


def test_selecting_an_unknown_paper_fails() -> None:
    with pytest.raises(ValueError, match="not in candidates"):
        build({"PMC999": StudyType.RCT})


def test_reason_for_an_unknown_paper_fails() -> None:
    with pytest.raises(ValueError, match="not in candidates"):
        build({}, {"PMC999": "typo"})


def test_reason_for_a_selected_paper_fails() -> None:
    with pytest.raises(ValueError, match="both selected"):
        build({"PMC1": StudyType.RCT}, {"PMC1": "no"})


def test_duplicate_candidates_fail() -> None:
    with pytest.raises(ValueError, match="duplicate PMCIDs"):
        build({}, candidates=[paper(1), paper(1)])


def test_manifest_rejects_a_paper_listed_twice() -> None:
    data = build({"PMC1": StudyType.RCT}).model_dump()
    data["rejected"].append({"pmcid": "PMC1", "reason": "also here"})
    with pytest.raises(ValueError, match="more than once"):
        Manifest.model_validate(data)


def test_explicit_reason_overrides_the_default() -> None:
    manifest = build({}, {"PMC1": "eligible, not selected: trial design paper"})
    assert manifest.rejected[0].reason == "eligible, not selected: trial design paper"


@pytest.mark.parametrize(
    ("license", "pub_types", "reason"),
    [
        ("cc by-nc", "Review", "license: cc by-nc"),
        ("", "", "no license listed"),
        ("cc by", "Published Erratum", "eligible, not selected: erratum or correction"),
        ("cc by", "case-report", "eligible, not selected: case report"),
        ("cc by", "Letter", "eligible, not selected: editorial, letter or commentary"),
        (
            "cc by",
            "Meta-Analysis; review-article",
            "eligible, not selected: systematic review or meta-analysis, bucket full",
        ),
        (
            "cc by",
            "Randomized Controlled Trial",
            "eligible, not selected: randomised trial or trial analysis, bucket full",
        ),
        (
            "cc by",
            "review-article; Review",
            "eligible, not selected: narrative or other review",
        ),
        ("cc by", "", "eligible, not selected: lower priority for the study-type mix"),
    ],
)
def test_rejection_reason(license: str, pub_types: str, reason: str) -> None:
    assert rejection_reason(paper(1, license, pub_types)) == reason


def test_write_manifest_round_trip(tmp_path: Path) -> None:
    manifest = build({"PMC1": StudyType.RCT})
    path = tmp_path / "manifest.json"
    write_manifest(manifest, path)
    assert Manifest.model_validate_json(path.read_text(encoding="utf-8")) == manifest
