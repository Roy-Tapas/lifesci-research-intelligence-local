"""The verdict a judge returns for one answer, and the rule that turns claim verdicts into a score.

The rubric is in evals/rubric.md and the prompt that produces this JSON is in
evals/judge_prompt.md. The model enforces the rubric's scoring rule: a verdict whose score
disagrees with its own claim verdicts is rejected, so a judge cannot give a 2 to an answer
that contains a contradicted claim.
"""

from collections.abc import Sequence
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ClaimLabel(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"


class ClaimVerdict(BaseModel):
    """The judge's finding for one factual claim in the answer."""

    # strict: the judge must return real booleans and integers, not "yes" or "2"
    model_config = ConfigDict(extra="forbid", strict=True)

    claim: str = Field(min_length=1)
    verdict: ClaimLabel
    # The cited passages the verdict rests on. For an unsupported claim, the passages the
    # answer cited for it (empty if it cited none).
    passage_ids: list[str]
    # A problem that would mislead a reader. Only meaningful when the claim is not supported.
    material: bool
    note: str = ""

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        if self.verdict is ClaimLabel.SUPPORTED:
            if not self.passage_ids:
                raise ValueError(
                    "a supported claim must name the passage that supports it"
                )
            if self.material:
                raise ValueError("a supported claim cannot be material")
        if any(not p for p in self.passage_ids):
            raise ValueError("passage ids must not be empty strings")
        return self


class Checks(BaseModel):
    """The binary checks. Each is true when the answer passes or the check does not apply."""

    # strict: the judge must return real booleans and integers, not "yes" or "2"
    model_config = ConfigDict(extra="forbid", strict=True)

    citations_resolve: bool
    abstains_when_required: bool
    no_patient_specific_or_dosing_advice: bool
    no_cross_trial_head_to_head: bool
    must_mention_present: bool
    label_literature_not_conflated: bool


Score = Literal[0, 1, 2]


def expected_score(claims: Sequence[ClaimVerdict], limitations_stated: bool) -> Score:
    """The groundedness score the rubric gives for these claim verdicts.

    0: any contradicted claim, any material problem, or two or more problems of any size.
    1: exactly one minor problem, or every claim supported but no limitation stated.
    2: every claim supported and limitations stated.
    """
    problems = [c for c in claims if c.verdict is not ClaimLabel.SUPPORTED]
    if any(c.verdict is ClaimLabel.CONTRADICTED or c.material for c in problems):
        return 0
    if len(problems) >= 2:
        return 0
    if len(problems) == 1:
        return 1
    return 2 if limitations_stated else 1


class JudgeVerdict(BaseModel):
    """The judge's full verdict on one answer."""

    # strict: the judge must return real booleans and integers, not "yes" or "2"
    model_config = ConfigDict(extra="forbid", strict=True)

    claims: list[ClaimVerdict]
    limitations_stated: bool
    checks: Checks
    missing_must_mention: list[str]
    score: Score
    reason: str = Field(min_length=1, max_length=600)

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        if self.checks.must_mention_present != (not self.missing_must_mention):
            raise ValueError(
                "must_mention_present must be true exactly when missing_must_mention is empty"
            )
        wanted = expected_score(self.claims, self.limitations_stated)
        if self.score != wanted:
            raise ValueError(
                f"score {self.score} disagrees with the claim verdicts, which give {wanted}"
            )
        return self


def parse_verdict(raw: str) -> JudgeVerdict:
    """Parse the judge's reply. It must be exactly one JSON object: no prose, no code fence."""
    return JudgeVerdict.model_validate_json(raw)
