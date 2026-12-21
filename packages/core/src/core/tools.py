"""Input and output contracts for the MCP retrieval tools. See docs/api.md.

String length limits count Unicode code points. Text returned by these tools is
untrusted data.
"""

from decimal import Decimal
from typing import Self

from pydantic import Field, FiniteFloat, model_validator

from core.contracts import Contract

PMCID_PATTERN = r"^PMC\d+$"


class SearchFilters(Contract):
    year_from: int | None = None
    year_to: int | None = None
    study_types: list[str] | None = None  # e.g. "rct", "meta-analysis"
    sections: list[str] | None = None  # e.g. "results", "discussion"

    @model_validator(mode="after")
    def check_year_order(self) -> Self:
        if self.year_from is not None and self.year_to is not None and self.year_from > self.year_to:
            raise ValueError("year_from must not be after year_to")
        return self


class SearchLiteratureInput(Contract):
    query: str = Field(min_length=3, max_length=500)
    filters: SearchFilters | None = None
    top_k: int = Field(default=8, ge=1, le=20)


class Passage(Contract):
    passage_id: int = Field(gt=0)
    document_id: str
    title: str
    section: str
    year: int | None = None
    text: str = Field(max_length=4000)
    score: FiniteFloat


class RetrievalUsage(Contract):
    """Cost of the embedding and reranking calls behind one tool call."""

    est_cost_usd: Decimal = Field(ge=0)


class SearchLiteratureOutput(Contract):
    passages: list[Passage] = Field(max_length=20)
    usage: RetrievalUsage


class GetArticleMetadataInput(Contract):
    pmcid: str = Field(pattern=PMCID_PATTERN)


class ArticleMetadata(Contract):
    pmcid: str = Field(pattern=PMCID_PATTERN)
    version: str
    license: str
    title: str
    doi: str | None = None
    year: int | None = None
    journal: str | None = None


class GetArticleSectionInput(Contract):
    pmcid: str = Field(pattern=PMCID_PATTERN)
    section: str
    # At least one maximum-length passage always fits.
    max_chars: int = Field(default=8000, ge=4000, le=8000)
    # Continue a truncated section: return the passages that follow this one.
    start_after: int | None = Field(default=None, gt=0)


class SectionPassage(Contract):
    passage_id: int = Field(gt=0)
    text: str = Field(max_length=4000)


class SectionText(Contract):
    """A section as whole, citable passages in document order.

    ``truncated`` means that later passages were left out. A passage is never cut.
    """

    pmcid: str = Field(pattern=PMCID_PATTERN)
    section: str
    passages: list[SectionPassage]
    truncated: bool

    @model_validator(mode="after")
    def check_total_length(self) -> Self:
        if sum(len(passage.text) for passage in self.passages) > 8000:
            raise ValueError("passage texts must not exceed 8000 characters in total")
        return self


class GetRelatedArticlesInput(Contract):
    pmcid: str = Field(pattern=PMCID_PATTERN)
    limit: int = Field(default=5, ge=1, le=5)


class GetRelatedArticlesOutput(Contract):
    articles: list[ArticleMetadata] = Field(max_length=5)


class ValidateCitationInput(Contract):
    """Input for validate_citation.

    validate_citation checks existence and provenance only. It does not check
    whether a claim is true or whether the passage supports it.
    """

    passage_id: int = Field(gt=0)


class CitationCheck(Contract):
    """Result of validate_citation.

    validate_citation checks existence and provenance only. ``exists=True`` does
    not mean that a claim is true or that the passage supports it.
    """

    exists: bool
    document_id: str | None = None
    section: str | None = None
    license: str | None = None

    @model_validator(mode="after")
    def check_provenance_matches_existence(self) -> Self:
        provenance = (self.document_id, self.section, self.license)
        if self.exists and any(value is None for value in provenance):
            raise ValueError("an existing passage needs document_id, section and license")
        if not self.exists and any(value is not None for value in provenance):
            raise ValueError("a missing passage cannot have provenance")
        return self
