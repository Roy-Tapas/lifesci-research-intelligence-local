"""Saved record of a baseline golden run, so results are never lost."""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from core.contracts import Contract
from pydantic import Field

from lifesci_agent.baseline import BaselineResult


class QuestionRecord(Contract):
    id: str
    question: str
    should_abstain: bool
    result: BaselineResult


class RunRecord(Contract):
    created_utc: datetime
    total_cost_usd: Decimal
    questions: list[QuestionRecord] = Field(default_factory=list)


def build_record(
    items: Sequence[tuple[str, str, bool, BaselineResult]], now: datetime | None = None
) -> RunRecord:
    """Items are (id, question, should_abstain, result)."""
    questions = [
        QuestionRecord(id=i, question=q, should_abstain=a, result=r)
        for i, q, a, r in items
    ]
    return RunRecord(
        created_utc=now or datetime.now(UTC),
        total_cost_usd=sum(
            (x.result.usage.est_cost_usd for x in questions), Decimal(0)
        ),
        questions=questions,
    )


def save_record(record: RunRecord, folder: Path) -> Path:
    """Write the record as JSON under ``folder`` and return the path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"baseline-run-{record.created_utc:%Y%m%dT%H%M%SZ}.json"
    path.write_text(record.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    return path
