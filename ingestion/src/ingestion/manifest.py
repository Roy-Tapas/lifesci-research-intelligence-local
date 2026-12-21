"""Build the corpus manifest: the selected papers, and a reason for every other candidate."""

from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ingestion.discover import Candidate
from ingestion.topup import is_eligible


class StudyType(StrEnum):
    RCT = "randomised_controlled_trial"
    SYSTEMATIC_REVIEW = "systematic_review_meta_analysis"
    CARDIOVASCULAR_RENAL = "cardiovascular_renal_outcome"
    SAFETY = "safety_adverse_event"
    MECHANISM = "mechanism"


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pmcid: str = Field(pattern=r"^PMC\d+$")
    doi: str
    title: str = Field(min_length=1)
    year: int
    license: Literal["cc by", "cc0"]
    study_type: StudyType
    license_spot_checked: bool = False


class Rejection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pmcid: str = Field(pattern=r"^PMC\d+$")
    reason: str = Field(min_length=1)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest_version: int = Field(gt=0)
    created: date
    selection_rule: str = Field(min_length=1)
    documents: list[Document]
    rejected: list[Rejection]

    @model_validator(mode="after")
    def each_paper_appears_once(self) -> Self:
        pmcids = [d.pmcid for d in self.documents] + [r.pmcid for r in self.rejected]
        duplicates = sorted({p for p in pmcids if pmcids.count(p) > 1})
        if duplicates:
            raise ValueError(f"PMCIDs listed more than once: {duplicates}")
        return self


def rejection_reason(candidate: Candidate) -> str:
    """The default reason for leaving a candidate out, from its licence and pub_types."""
    if not is_eligible(candidate):
        license = candidate.license.strip().lower()
        return f"license: {license}" if license else "no license listed"
    types = {t.strip().lower() for t in candidate.pub_types.split(";")}
    prefix = "eligible, not selected: "
    if types & {"published erratum", "correction"}:
        return prefix + "erratum or correction"
    if "case-report" in types or "case reports" in types:
        return prefix + "case report"
    if types & {"editorial", "letter", "article-commentary", "discussion"}:
        return prefix + "editorial, letter or commentary"
    if types & {"systematic review", "systematic-review", "meta-analysis"}:
        return prefix + "systematic review or meta-analysis, bucket full"
    if "randomized controlled trial" in types:
        return prefix + "randomised trial or trial analysis, bucket full"
    if types & {"review", "review-article"}:
        return prefix + "narrative or other review"
    return prefix + "lower priority for the study-type mix"


def build_manifest(
    candidates: Sequence[Candidate],
    selection: Mapping[str, StudyType],
    *,
    version: int,
    created: date,
    selection_rule: str,
    reasons: Mapping[str, str] | None = None,
) -> Manifest:
    """Split candidates into selected documents and rejections.

    Raises ValueError if a selected PMCID is unknown or not openly licensed, or if a
    reason is given for a paper that is selected or unknown.
    """
    reasons = reasons or {}
    by_id = {c.pmcid: c for c in candidates}
    if len(by_id) != len(candidates):
        raise ValueError("duplicate PMCIDs in candidates")
    unknown = sorted((selection.keys() | reasons.keys()) - by_id.keys())
    if unknown:
        raise ValueError(f"PMCIDs not in candidates: {unknown}")
    ineligible = sorted(p for p in selection if not is_eligible(by_id[p]))
    if ineligible:
        raise ValueError(f"selected PMCIDs without an accepted license: {ineligible}")
    contradictory = sorted(selection.keys() & reasons.keys())
    if contradictory:
        raise ValueError(
            f"PMCIDs both selected and given a rejection reason: {contradictory}"
        )

    order = list(StudyType)
    documents = [
        Document.model_validate(
            {
                **by_id[pmcid].model_dump(exclude={"journal", "pub_types", "license"}),
                "license": by_id[pmcid].license.strip().lower(),
                "study_type": study_type,
            }
        )
        for pmcid, study_type in selection.items()
    ]
    documents.sort(key=lambda d: (order.index(d.study_type), d.year, d.pmcid))
    rejected = [
        Rejection(pmcid=c.pmcid, reason=reasons.get(c.pmcid) or rejection_reason(c))
        for c in candidates
        if c.pmcid not in selection
    ]
    return Manifest(
        manifest_version=version,
        created=created,
        selection_rule=selection_rule,
        documents=documents,
        rejected=rejected,
    )


def write_manifest(manifest: Manifest, path: Path) -> None:
    """Write the manifest as indented UTF-8 JSON."""
    path.write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
    )
