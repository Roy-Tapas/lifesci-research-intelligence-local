from typing import Any

import pytest
from core.tools import (
    ArticleMetadata,
    CitationCheck,
    GetArticleMetadataInput,
    GetArticleSectionInput,
    GetRelatedArticlesInput,
    GetRelatedArticlesOutput,
    Passage,
    RetrievalUsage,
    SearchFilters,
    SearchLiteratureInput,
    SearchLiteratureOutput,
    SectionPassage,
    SectionText,
    ValidateCitationInput,
)
from pydantic import ValidationError

PMCID = "PMC123456"


def passage_data(**changes: Any) -> dict[str, Any]:
    return {
        "passage_id": 1,
        "document_id": PMCID,
        "title": "A trial",
        "section": "results",
        "text": "text",
        "score": 0.5,
    } | changes


def test_top_k_21_is_rejected() -> None:
    with pytest.raises(ValidationError):
        SearchLiteratureInput(query="glp-1", top_k=21)


def test_2_character_query_is_rejected() -> None:
    with pytest.raises(ValidationError):
        SearchLiteratureInput(query="ab")


def test_max_chars_8001_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GetArticleSectionInput(pmcid=PMCID, section="results", max_chars=8001)


@pytest.mark.parametrize(("length", "valid"), [(3, True), (500, True), (501, False)])
def test_query_bounds(length: int, valid: bool) -> None:
    data = {"query": "q" * length}
    if valid:
        SearchLiteratureInput.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            SearchLiteratureInput.model_validate(data)


@pytest.mark.parametrize(("top_k", "valid"), [(0, False), (1, True), (20, True)])
def test_top_k_bounds(top_k: int, valid: bool) -> None:
    data = {"query": "glp-1", "top_k": top_k}
    if valid:
        SearchLiteratureInput.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            SearchLiteratureInput.model_validate(data)


def test_search_defaults() -> None:
    search = SearchLiteratureInput(query="glp-1")
    assert search.top_k == 8
    assert search.filters is None


def test_year_order() -> None:
    SearchFilters(year_from=2020, year_to=2020)
    with pytest.raises(ValidationError):
        SearchFilters(year_from=2024, year_to=2020)


@pytest.mark.parametrize(("length", "valid"), [(4000, True), (4001, False)])
def test_passage_text_bounds(length: int, valid: bool) -> None:
    data = passage_data(text="t" * length)
    if valid:
        Passage.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            Passage.model_validate(data)


@pytest.mark.parametrize("bad", [{"passage_id": 0}, {"score": float("nan")}])
def test_passage_rejects_invalid_values(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Passage.model_validate(passage_data(**bad))


def test_search_output_limit() -> None:
    usage = {"est_cost_usd": "0.001"}
    SearchLiteratureOutput.model_validate({"passages": [passage_data()] * 20, "usage": usage})
    with pytest.raises(ValidationError):
        SearchLiteratureOutput.model_validate({"passages": [passage_data()] * 21, "usage": usage})


def test_search_output_requires_usage() -> None:
    with pytest.raises(ValidationError):
        SearchLiteratureOutput.model_validate({"passages": []})


def test_retrieval_usage_rejects_negative_cost() -> None:
    with pytest.raises(ValidationError):
        RetrievalUsage.model_validate({"est_cost_usd": "-0.01"})


@pytest.mark.parametrize(("start_after", "valid"), [(None, True), (7, True), (0, False)])
def test_start_after(start_after: int | None, valid: bool) -> None:
    data = {"pmcid": PMCID, "section": "results", "start_after": start_after}
    if valid:
        GetArticleSectionInput.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            GetArticleSectionInput.model_validate(data)


@pytest.mark.parametrize("pmcid", ["", "123456", "PMC", "pmc123", "PMC12a"])
def test_invalid_pmcid_is_rejected(pmcid: str) -> None:
    with pytest.raises(ValidationError):
        GetArticleMetadataInput(pmcid=pmcid)


def test_article_metadata_optional_fields() -> None:
    article = ArticleMetadata(pmcid=PMCID, version="1", license="CC BY", title="A trial")
    assert (article.doi, article.year, article.journal) == (None, None, None)


def test_max_chars_default_and_upper_bound() -> None:
    assert GetArticleSectionInput(pmcid=PMCID, section="results").max_chars == 8000


@pytest.mark.parametrize(("max_chars", "valid"), [(3999, False), (4000, True), (8000, True)])
def test_max_chars_bounds(max_chars: int, valid: bool) -> None:
    data = {"pmcid": PMCID, "section": "results", "max_chars": max_chars}
    if valid:
        GetArticleSectionInput.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            GetArticleSectionInput.model_validate(data)


@pytest.mark.parametrize("bad", [{"passage_id": 0}, {"text": "t" * 4001}, {"passage_id": None}])
def test_section_passage_rejects_invalid_values(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SectionPassage.model_validate({"passage_id": 1, "text": "text"} | bad)


def test_section_text_returns_passage_ids() -> None:
    section = SectionText.model_validate(
        {
            "pmcid": PMCID,
            "section": "results",
            "passages": [{"passage_id": 7, "text": "a"}, {"passage_id": 9, "text": "b"}],
            "truncated": False,
        }
    )
    assert [passage.passage_id for passage in section.passages] == [7, 9]


def test_section_text_rejects_text_blob() -> None:
    with pytest.raises(ValidationError):
        SectionText.model_validate(
            {"pmcid": PMCID, "section": "results", "text": "blob", "truncated": False}
        )


def test_section_text_total_limit() -> None:
    full = [SectionPassage(passage_id=i, text="t" * 4000) for i in (1, 2)]
    SectionText(pmcid=PMCID, section="results", passages=full, truncated=True)
    with pytest.raises(ValidationError):
        SectionText(
            pmcid=PMCID,
            section="results",
            passages=[*full, SectionPassage(passage_id=3, text="t")],
            truncated=True,
        )


def test_related_limit() -> None:
    assert GetRelatedArticlesInput(pmcid=PMCID).limit == 5
    with pytest.raises(ValidationError):
        GetRelatedArticlesInput(pmcid=PMCID, limit=6)


def test_related_output_limit() -> None:
    article = {"pmcid": PMCID, "version": "1", "license": "CC BY", "title": "A trial"}
    GetRelatedArticlesOutput.model_validate({"articles": [article] * 5})
    with pytest.raises(ValidationError):
        GetRelatedArticlesOutput.model_validate({"articles": [article] * 6})


def test_validate_citation_input_requires_positive_id() -> None:
    ValidateCitationInput(passage_id=1)
    with pytest.raises(ValidationError):
        ValidateCitationInput(passage_id=0)


@pytest.mark.parametrize(
    ("data", "valid"),
    [
        ({"exists": True, "document_id": PMCID, "section": "results", "license": "CC0"}, True),
        ({"exists": False}, True),
        ({"exists": True, "document_id": PMCID}, False),
        ({"exists": False, "license": "CC0"}, False),
    ],
)
def test_citation_check_provenance(data: dict[str, Any], valid: bool) -> None:
    if valid:
        CitationCheck.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            CitationCheck.model_validate(data)
