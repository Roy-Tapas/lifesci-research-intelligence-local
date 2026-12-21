"""Tests for lifesci_agent.baseline_record."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from core.contracts import RunStatus
from lifesci_agent.baseline import BaselineResult, Usage
from lifesci_agent.baseline_record import build_record, save_record

NOW = datetime(2026, 12, 20, 18, 0, 0, tzinfo=UTC)


def result(cost: str) -> BaselineResult:
    return BaselineResult(
        status=RunStatus.SUCCEEDED,
        answer="a",
        model="m",
        usage=Usage(est_cost_usd=Decimal(cost)),
    )


def test_build_record_sums_cost() -> None:
    rec = build_record(
        [("q1", "Q1?", False, result("0.02")), ("q2", "Q2?", True, result("0.01"))],
        now=NOW,
    )
    assert rec.total_cost_usd == Decimal("0.03")
    assert [q.id for q in rec.questions] == ["q1", "q2"]


def test_save_record_writes_json(tmp_path: Path) -> None:
    rec = build_record([("q1", "Q1?", False, result("0.02"))], now=NOW)
    path = save_record(rec, tmp_path / "out")
    assert path.name == "baseline-run-20261220T180000Z.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["questions"][0]["id"] == "q1"
