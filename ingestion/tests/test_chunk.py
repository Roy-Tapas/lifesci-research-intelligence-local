"""Tests for ingestion.chunk."""

from collections import Counter
from pathlib import Path

import pytest
from evals.golden import load_golden
from ingestion.chunk import (
    Chunk,
    _is_sentence_end,
    approx_tokens,
    chunk_article,
    chunk_section,
)
from ingestion.parse import Article, Section, normalise_text, parse_article

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
GOLDEN = ROOT / "evals" / "golden_v1.jsonl"

# max_tokens=130 -> 100 words, overlap_tokens=26 -> 20 words, snap zone = last 15 words
SMALL = {"max_tokens": 130, "overlap_tokens": 26}


def words(n: int, prefix: str = "w") -> list[str]:
    return [f"{prefix}{i}" for i in range(n)]


def test_empty_and_short_text() -> None:
    assert chunk_section("") == []
    assert chunk_section("  \n ") == []
    assert chunk_section("One short text.") == ["One short text."]


def test_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        chunk_section("a b", max_tokens=100, overlap_tokens=100)
    with pytest.raises(ValueError):
        chunk_section("a b", max_tokens=100, overlap_tokens=-1)


def test_window_size_and_overlap() -> None:
    chunks = chunk_section(" ".join(words(300)), **SMALL)
    split = [c.split() for c in chunks]
    assert len(split[0]) == 100
    assert split[1][:20] == split[0][-20:]
    assert split[1][0] == "w80"
    assert split[-1][-1] == "w299"
    assert all(len(s) <= 100 + 40 for s in split)


def test_cuts_at_last_sentence_end_in_final_15_percent() -> None:
    w = words(300)
    w[88] += "."  # inside the zone (words 85..99), earlier
    w[95] += "."  # inside the zone, last
    w[96] = "Next"  # a sentence end needs a non-lowercase next word
    w[89] = "Next"
    first = chunk_section(" ".join(w), **SMALL)[0].split()
    assert first[-1] == "w95."
    assert len(first) == 96


def test_sentence_end_outside_zone_is_ignored() -> None:
    w = words(300)
    w[60] += "."  # far before the last 15%
    first = chunk_section(" ".join(w), **SMALL)[0].split()
    assert len(first) == 100  # fell back to a word boundary


@pytest.mark.parametrize(
    ("word", "nxt", "expected"),
    [
        ("done.", "Next", True),
        ("done.)", "Next", True),
        ("5.", "Next", True),
        ("done?", "Next", True),
        ("2.4", "mg", False),
        ("0.05", "was", False),
        ("al.", "Showed", False),
        ("al.", "showed", False),
        ("e.g.", "the", False),
        ("e.g.", "The", False),
        ("i.e.", "The", False),
        ("J.", "Smith", False),
        ("done.", "lowercase", False),
        ("plain", "Next", False),
    ],
)
def test_is_sentence_end(word: str, nxt: str, expected: bool) -> None:
    assert _is_sentence_end(word, nxt) is expected


def test_decimal_and_abbreviations_not_used_as_cut() -> None:
    w = words(300)
    w[95] = "2.4"
    w[96] = "mg"
    w[90] = "al."
    w[91] = "Next"
    first = chunk_section(" ".join(w), **SMALL)[0].split()
    assert len(first) == 100


def test_tiny_tail_is_merged() -> None:
    # 100-word window, tail of 39 words -> merged
    chunks = chunk_section(" ".join(words(139)), **SMALL)
    assert len(chunks) == 1
    assert len(chunks[0].split()) == 139


def test_tail_of_forty_words_stays_separate() -> None:
    chunks = chunk_section(" ".join(words(140)), **SMALL)
    assert len(chunks) == 2
    assert chunks[1].split()[-1] == "w139"


def test_approx_tokens_rounding() -> None:
    assert approx_tokens(100) == 130
    assert approx_tokens(0) == 0
    assert approx_tokens(3) == 4


def test_chunk_article_respects_sections() -> None:
    article = Article(
        pmcid="PMC1",
        title="T",
        sections=[
            Section(name="introduction", title="Intro", text=" ".join(words(1000))),
            Section(name="methods", title="Methods", text=" ".join(words(10, "m"))),
        ],
    )
    chunks = chunk_article(article)
    assert all(isinstance(c, Chunk) for c in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert [c.section_name for c in chunks][-1] == "methods"
    assert chunks[-1].text.startswith("m0")
    assert not any("m0" in c.text for c in chunks if c.section_name == "introduction")
    assert {c.pmcid for c in chunks} == {"PMC1"}
    assert chunks[0].section_title == "Intro"
    assert chunks[0].approx_tokens == approx_tokens(len(chunks[0].text.split()))


@pytest.mark.skipif(
    len(list(RAW.glob("PMC*.xml"))) < 50, reason="the 50 raw papers are absent"
)
def test_every_golden_quote_sits_whole_in_a_chunk() -> None:
    by_paper: dict[str, list[str]] = {}
    all_chunks: list[Chunk] = []
    for path in sorted(RAW.glob("PMC*.xml")):
        chunks = chunk_article(parse_article(path))
        all_chunks.extend(chunks)
        by_paper[path.stem] = [normalise_text(c.text) for c in chunks]

    tokens = [c.approx_tokens for c in all_chunks]
    print(
        f"\nchunks={len(all_chunks)} avg_tokens={sum(tokens) / len(tokens):.1f} "
        f"max_tokens={max(tokens)}"
    )
    print("per section:", dict(Counter(c.section_name for c in all_chunks)))

    missing = []
    for question in load_golden(GOLDEN):
        for expected in question.expected:
            quote = normalise_text(expected.quote)
            if not any(quote in t for t in by_paper.get(expected.pmcid, [])):
                missing.append(f"{question.id} {expected.pmcid}: {quote[:70]!r}")
    assert not missing, "golden quotes not whole in any chunk:\n" + "\n".join(missing)
