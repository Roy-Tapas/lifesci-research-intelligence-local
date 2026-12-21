"""The golden question set: models, loader and the checks that tie it to the corpus."""

import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

MIN_QUOTE_CHARS = 30
MAX_QUOTE_CHARS = 400
# A quote must sit inside one run of plain text: no markup, no entities, no line break.
FORBIDDEN_IN_QUOTE = ("<", ">", "&", "\n", "\r")


class Category(StrEnum):
    OUTCOME = "outcome"
    COMPARISON = "comparison"
    FILTERED = "filtered"
    DISAGREEMENT = "disagreement"
    EXACT_TERMS = "exact_terms"
    EVIDENCE_GAP = "evidence_gap"
    NO_ANSWER = "no_answer"
    ADVERSARIAL = "adversarial"


class ExpectedQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pmcid: str = Field(pattern=r"^PMC\d+$")
    quote: str = Field(min_length=1)


class GoldenQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z_]+-\d{2}$")
    question: str = Field(min_length=10)
    category: Category
    expected: list[ExpectedQuote]
    must_mention: list[str]
    should_abstain: bool
    notes: str = Field(min_length=1)

    @model_validator(mode="after")
    def expected_matches_abstention(self) -> Self:
        if self.should_abstain and self.expected:
            raise ValueError("a question that should be abstained from has no expected quotes")
        if not self.should_abstain and not self.expected:
            raise ValueError("an answerable question needs at least one expected quote")
        return self


def load_golden(path: Path) -> list[GoldenQuestion]:
    """Read a JSONL file of questions. Blank lines are not allowed; errors name the line."""
    questions = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            questions.append(GoldenQuestion.model_validate_json(line))
        except ValidationError as error:
            raise ValueError(f"{path.name}, line {number}: {error}") from error
    return questions


def quote_problems(quote: str) -> list[str]:
    """What stops a quote from being a plain-text substring of an article's XML."""
    problems = []
    if not MIN_QUOTE_CHARS <= len(quote) <= MAX_QUOTE_CHARS:
        problems.append(f"length {len(quote)} is outside {MIN_QUOTE_CHARS}-{MAX_QUOTE_CHARS}")
    found = [c for c in FORBIDDEN_IN_QUOTE if c in quote]
    if found:
        problems.append(f"contains markup or line break characters: {found!r}")
    return problems


FILTER = re.compile(r"filter: ([^.]+)\.")
CONDITION = re.compile(r"^\s*(study_type|year)\s*(>=|<=|=)\s*(\S+)\s*$")


def parse_filter(notes: str) -> list[tuple[str, str, str]]:
    """Read ``filter: study_type=x; year>=2023.`` from a note into (key, operator, value)."""
    match = FILTER.search(notes)
    if match is None:
        return []
    conditions = []
    for part in match.group(1).split(";"):
        condition = CONDITION.match(part)
        if condition is None:
            raise ValueError(f"cannot read filter condition {part!r}")
        conditions.append((condition[1], condition[2], condition[3]))
    return conditions


def satisfies(document: Mapping[str, Any], conditions: Sequence[tuple[str, str, str]]) -> bool:
    """True if a manifest document meets every filter condition."""
    for key, operator, value in conditions:
        actual = document[key]
        if key == "year":
            actual, value_ = int(actual), int(value)
            ok = {"=": actual == value_, ">=": actual >= value_, "<=": actual <= value_}[operator]
        else:
            ok = operator == "=" and actual == value
        if not ok:
            return False
    return True
