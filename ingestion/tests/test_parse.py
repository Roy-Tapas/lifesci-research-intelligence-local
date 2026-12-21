"""Tests for ingestion.parse."""

import re
from pathlib import Path

import pytest
from evals.golden import load_golden
from ingestion.parse import (
    Article,
    Section,
    element_text,
    normalise_section_name,
    normalise_text,
    parse_article,
)
from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
GOLDEN = ROOT / "evals" / "golden_v1.jsonl"
REAL_FILES = ["PMC10372755", "PMC10667099"]


def write_article(
    tmp_path: Path, body: str, front_extra: str = "", doctype: str = ""
) -> Path:
    path = tmp_path / "PMC123.xml"
    path.write_text(
        f"""<?xml version="1.0"?>{doctype}
<article><front><article-meta>
<article-id pub-id-type="pmcid">PMC123</article-id>
<title-group><article-title>A <italic>test</italic> title</article-title></title-group>
{front_extra}
</article-meta></front>{body}</article>""",
        encoding="utf-8",
    )
    return path


def sections_of(tmp_path: Path, body: str, front_extra: str = "") -> list[Section]:
    return parse_article(write_article(tmp_path, body, front_extra)).sections


def test_normalise_text_handles_unicode_spaces_and_runs() -> None:
    assert normalise_text("a b c d \n\t e ") == "a b c d e"
    assert normalise_text("− 15.2") == "− 15.2"  # the minus sign is untouched


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Introduction", "introduction"),
        ("Background", "introduction"),
        ("Main", "introduction"),
        ("1. Main", "introduction"),
        ("1. Introduction", "introduction"),
        ("Methods", "methods"),
        ("Materials and Methods", "methods"),
        ("Research Design and Methods", "methods"),
        ("Results:", "results"),
        ("DISCUSSION", "discussion"),
        ("Conclusion", "conclusions"),
        ("Conclusions", "conclusions"),
        ("Strengths and limitations", "other"),
        ("", "other"),
    ],
)
def test_normalise_section_name(title: str, expected: str) -> None:
    assert normalise_section_name(title) == expected


def test_element_text_keeps_inline_text_without_spaces() -> None:
    element = etree.fromstring(
        "<p>HbA<sub>1c</sub> of <italic>5</italic>m<sup>2</sup>.</p>"
    )
    assert element_text(element) == "HbA1c of 5m2."


@pytest.mark.parametrize(
    "skipped",
    [
        "<fig><caption><p>FIGTEXT</p></caption></fig>",
        "<table-wrap><table><tr><td>FIGTEXT</td></tr></table></table-wrap>",
        "<disp-formula><mml>FIGTEXT</mml></disp-formula>",
        "<supplementary-material><p>FIGTEXT</p></supplementary-material>",
        "<ref-list><ref><p>FIGTEXT</p></ref></ref-list>",
    ],
)
def test_skip_rules_drop_element_and_descendants_but_keep_tail(
    tmp_path: Path, skipped: str
) -> None:
    body = f"<body><sec><title>Results</title><p>Before {skipped} after.</p>{skipped}</sec></body>"
    (section,) = sections_of(tmp_path, body)
    assert "FIGTEXT" not in section.text
    assert section.text == "Before after."


def test_nested_subsection_stays_under_parent_with_its_title(tmp_path: Path) -> None:
    body = (
        "<body><sec><title>Methods</title><p>One.</p>"
        "<sec><title>Statistics</title><p>Two.</p></sec></sec></body>"
    )
    (section,) = sections_of(tmp_path, body)
    assert (section.name, section.title) == ("methods", "Methods")
    assert section.text == "One.\nStatistics\nTwo."


def test_unknown_section_keeps_original_title(tmp_path: Path) -> None:
    body = (
        "<body><sec><title>Strengths and limitations</title><p>Text.</p></sec></body>"
    )
    (section,) = sections_of(tmp_path, body)
    assert (section.name, section.title) == ("other", "Strengths and limitations")


def test_abstract_selection_and_order(tmp_path: Path) -> None:
    front = (
        '<abstract abstract-type="teaser"><p>TEASER</p></abstract>'
        '<abstract abstract-type="web-summary"><p>WEBSUMMARY</p></abstract>'
        '<abstract abstract-type="highlights"><title>Highlights</title><p>High.</p></abstract>'
        '<abstract abstract-type="key-points"><title>Key Points</title><p>Points.</p></abstract>'
        "<abstract><sec><title>Aim</title><p>Main.</p></sec></abstract>"
    )
    body = "<body><sec><title>Results</title><p>R.</p></sec></body>"
    sections = sections_of(tmp_path, body, front)
    assert [(s.name, s.title) for s in sections] == [
        ("abstract", "Highlights"),
        ("abstract", "Key Points"),
        ("abstract", "Abstract"),
        ("results", "Results"),
    ]
    assert sections[2].text == "Aim\nMain."
    assert all("TEASER" not in s.text and "WEBSUMMARY" not in s.text for s in sections)


def test_body_with_attributes_loose_text_and_no_body(tmp_path: Path) -> None:
    body = (
        '<body id="b1"><p>Loose.</p><sec><title>Results</title><p>R.</p></sec></body>'
    )
    sections = sections_of(tmp_path, body)
    assert [(s.name, s.title, s.text) for s in sections] == [
        ("other", "Body", "Loose."),
        ("results", "Results", "R."),
    ]
    assert sections_of(tmp_path, "") == []


def test_parse_article_reads_ids_title_and_ignores_external_dtd(tmp_path: Path) -> None:
    doctype = '<!DOCTYPE article PUBLIC "-//X//DTD//EN" "http://127.0.0.1:9/none.dtd">'
    path = write_article(
        tmp_path,
        "<body><sec><title>Results</title><p>HbA<sub>1c</sub> fell.</p></sec></body>",
        doctype=doctype,
    )
    article = parse_article(path)
    assert isinstance(article, Article)
    assert (article.pmcid, article.title) == ("PMC123", "A test title")
    assert article.full_text == "HbA1c fell."


def test_pmcid_falls_back_to_file_name(tmp_path: Path) -> None:
    path = tmp_path / "PMC77.xml"
    path.write_text(
        "<article><front><article-meta/></front></article>", encoding="utf-8"
    )
    assert parse_article(path).pmcid == "PMC77"


def test_missing_front_raises(tmp_path: Path) -> None:
    path = tmp_path / "PMC1.xml"
    path.write_text("<article/>", encoding="utf-8")
    with pytest.raises(ValueError, match="front"):
        parse_article(path)


@pytest.mark.skipif(not RAW.exists(), reason="data/raw is not present")
@pytest.mark.parametrize("stem", REAL_FILES)
def test_real_article(stem: str) -> None:
    path = RAW / f"{stem}.xml"
    if not path.exists():
        pytest.skip(f"{path.name} is not present")
    article = parse_article(path)
    assert article.pmcid == stem
    assert article.title
    assert article.sections[0].name == "abstract"
    assert {"methods", "results", "discussion"} <= {s.name for s in article.sections}
    assert not re.search(r"</?[a-z]+[ >]", article.full_text)  # no markup left


@pytest.mark.skipif(
    len(list(RAW.glob("PMC*.xml"))) < 50, reason="the 50 raw papers are absent"
)
def test_every_golden_quote_is_in_its_parsed_paper() -> None:
    texts = {
        path.stem: normalise_text(parse_article(path).full_text)
        for path in RAW.glob("PMC*.xml")
    }
    missing = []
    for question in load_golden(GOLDEN):
        for expected in question.expected:
            quote = normalise_text(expected.quote)
            if quote not in texts.get(expected.pmcid, ""):
                missing.append(f"{question.id} {expected.pmcid}: {quote[:70]!r}")
    assert not missing, "golden quotes not found in parsed text:\n" + "\n".join(missing)
