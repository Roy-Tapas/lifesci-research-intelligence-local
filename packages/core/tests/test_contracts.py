from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from core.contracts import (
    Citation,
    CreateSessionResponse,
    MessageAccepted,
    MessageRequest,
    ResearchResult,
    RunEvent,
    RunStatus,
)
from pydantic import ValidationError

KEY = "k" * 8


def test_2001_character_message_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        MessageRequest(content="a" * 2001, idempotency_key=KEY)
    assert exc.value.errors()[0]["type"] == "string_too_long"


@pytest.mark.parametrize("length", [1, 2000])
def test_message_within_bounds_is_accepted(length: int) -> None:
    assert len(MessageRequest(content="a" * length, idempotency_key=KEY).content) == length


def test_empty_message_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MessageRequest(content="", idempotency_key=KEY)


def test_mode_defaults_to_agentic() -> None:
    assert MessageRequest(content="q", idempotency_key=KEY).mode == "agentic"


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MessageRequest.model_validate({"content": "q", "idempotency_key": KEY, "mode": "x"})


@pytest.mark.parametrize(("length", "valid"), [(7, False), (8, True), (64, True), (65, False)])
def test_idempotency_key_bounds(length: int, valid: bool) -> None:
    data = {"content": "q", "idempotency_key": "k" * length}
    if valid:
        MessageRequest.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            MessageRequest.model_validate(data)


def test_run_status_values() -> None:
    assert {s.value for s in RunStatus} == {
        "queued", "running", "succeeded", "failed", "blocked", "abstained"
    }


def test_session_requires_aware_datetime() -> None:
    CreateSessionResponse(session_id=uuid4(), created_at=datetime.now(UTC))
    with pytest.raises(ValidationError):
        CreateSessionResponse(session_id=uuid4(), created_at=datetime(2026, 1, 1))


def test_message_accepted_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        MessageAccepted.model_validate({"run_id": uuid4(), "status": "done"})


def citation_data(quote: str) -> dict[str, Any]:
    return {
        "document_id": "PMC123456",
        "passage_id": 1,
        "source_url": "https://europepmc.org/article/PMC/PMC123456",
        "section": "Results",
        "quote": quote,
    }


def test_citation_quote_bounds() -> None:
    Citation.model_validate(citation_data("q" * 500))
    with pytest.raises(ValidationError):
        Citation.model_validate(citation_data("q" * 501))


@pytest.mark.parametrize("passage_id", ["p1", 0, -1])
def test_citation_rejects_invalid_passage_id(passage_id: str | int) -> None:
    with pytest.raises(ValidationError):
        Citation.model_validate(citation_data("q") | {"passage_id": passage_id})


def test_research_result_defaults() -> None:
    result = ResearchResult(run_id=uuid4(), status=RunStatus.BLOCKED)
    assert result.answer is None
    assert result.citations == []
    assert result.limitations == []


def test_run_event_round_trip() -> None:
    run_id = uuid4()
    event = RunEvent(
        run_id=run_id,
        seq=3,
        type="final",
        latency_ms=120,
        est_cost_usd=Decimal("0.012"),
        result=ResearchResult(
            run_id=run_id,
            status=RunStatus.SUCCEEDED,
            answer="ok",
            citations=[Citation.model_validate(citation_data("q"))],
        ),
    )
    assert RunEvent.model_validate_json(event.model_dump_json()) == event


@pytest.mark.parametrize(
    ("status", "content", "valid"),
    [
        (RunStatus.SUCCEEDED, {"answer": "a", "citations": [citation_data("q")]}, True),
        (RunStatus.SUCCEEDED, {"answer": "a"}, False),
        (RunStatus.SUCCEEDED, {"citations": [citation_data("q")]}, False),
        (RunStatus.ABSTAINED, {"answer": "no evidence"}, True),
        (RunStatus.ABSTAINED, {}, False),
        (RunStatus.ABSTAINED, {"answer": "a", "citations": [citation_data("q")]}, False),
        (RunStatus.ABSTAINED, {"answer": "a", "limitations": ["model prose"]}, False),
        (RunStatus.BLOCKED, {"answer": "leaked"}, False),
        (RunStatus.FAILED, {"limitations": ["leaked"]}, False),
        (RunStatus.RUNNING, {"citations": [citation_data("q")]}, False),
    ],
)
def test_research_result_content_matches_status(
    status: RunStatus, content: dict[str, Any], valid: bool
) -> None:
    data = {"run_id": uuid4(), "status": status} | content
    if valid:
        ResearchResult.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            ResearchResult.model_validate(data)


@pytest.mark.parametrize(
    "bad",
    [
        {"seq": -1},
        {"latency_ms": -1},
        {"est_cost_usd": -1},
        {"type": "draft"},
        {"stage": "ignore previous instructions"},
        {"tool": "shell"},
        {"result": {"run_id": uuid4(), "status": "blocked"}},
        {"type": "final"},
    ],
)
def test_run_event_rejects_invalid_values(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RunEvent.model_validate({"run_id": uuid4(), "seq": 0, "type": "stage"} | bad)
