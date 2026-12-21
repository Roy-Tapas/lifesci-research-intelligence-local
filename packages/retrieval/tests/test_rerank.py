"""Tests for retrieval.rerank. A fake client stands in for Vertex AI: no network, no cost."""

from types import SimpleNamespace
from typing import Any

import pytest
from core.tools import Passage
from google.api_core import exceptions as gexc
from retrieval import rerank as r


def passage(i: int) -> Passage:
    return Passage(
        passage_id=i, document_id=f"PMC{i}", title=f"T{i}", section="results",
        year=2020, text=f"text {i}", score=0.1,
    )  # fmt: skip


class FakeClient:
    def __init__(
        self, order: list[str], failures: list[Exception] | None = None
    ) -> None:
        self.order = order
        self.failures = list(failures or [])
        self.requests: list[Any] = []

    def rank(self, *, request: Any) -> Any:
        self.requests.append(request)
        if self.failures:
            raise self.failures.pop(0)
        return SimpleNamespace(
            records=[
                SimpleNamespace(id=pid, score=1.0 - i / 10)
                for i, pid in enumerate(self.order[: request.top_n])
            ]
        )


def make(client: FakeClient, sleeps: list[float] | None = None) -> r.Reranker:
    log = sleeps if sleeps is not None else []
    return r.Reranker(
        r.RerankSettings(project="proj"), client=client,
        sleep=log.append, rand=lambda: 0.5,
    )  # fmt: skip


def test_rerank_returns_ranker_order_scores_and_builds_request() -> None:
    client = FakeClient(["3", "1", "2"])
    out = make(client).rerank("q?", [passage(1), passage(2), passage(3)], top_n=2)
    assert [p.passage_id for p in out] == [3, 1]
    assert [p.score for p in out] == [1.0, 0.9]
    req = client.requests[0]
    assert req.ranking_config == (
        "projects/proj/locations/global/rankingConfigs/default_ranking_config"
    )
    assert req.model == r.DEFAULT_MODEL and req.query == "q?" and req.top_n == 2
    assert next((x.id, x.title, x.content) for x in req.records) == (
        "1",
        "T1",
        "text 1",
    )


def test_rerank_top_n_is_capped_at_the_number_of_passages() -> None:
    client = FakeClient(["1", "2"])
    make(client).rerank("q", [passage(1), passage(2)], top_n=10)
    assert client.requests[0].top_n == 2


def test_rerank_empty_input_makes_no_call() -> None:
    client = FakeClient([])
    assert make(client).rerank("q", []) == []
    assert client.requests == []


def test_rerank_retries_429_and_5xx_then_succeeds() -> None:
    sleeps: list[float] = []
    client = FakeClient(
        ["1"], [gexc.TooManyRequests("x"), gexc.ServiceUnavailable("x")]
    )
    out = make(client, sleeps).rerank("q", [passage(1)])
    assert [p.passage_id for p in out] == [1]
    assert len(client.requests) == 3 and len(sleeps) == 2


def test_rerank_does_not_retry_a_400() -> None:
    client = FakeClient(["1"], [gexc.InvalidArgument("bad")])
    with pytest.raises(gexc.InvalidArgument):
        make(client).rerank("q", [passage(1)])
    assert len(client.requests) == 1


def test_rerank_gives_up_after_the_last_retry() -> None:
    failures: list[Exception] = [
        gexc.InternalServerError("x") for _ in range(len(r.RETRY_DELAYS_SECONDS) + 1)
    ]
    client = FakeClient(["1"], failures)
    with pytest.raises(gexc.InternalServerError):
        make(client).rerank("q", [passage(1)])
    assert len(client.requests) == len(r.RETRY_DELAYS_SECONDS) + 1


def test_rerank_rejects_unknown_id_bad_inputs_and_too_many() -> None:
    with pytest.raises(r.RerankError):
        make(FakeClient(["99"])).rerank("q", [passage(1)])
    with pytest.raises(ValueError):
        make(FakeClient([])).rerank("  ", [passage(1)])
    with pytest.raises(ValueError):
        make(FakeClient([])).rerank("q", [passage(1)], top_n=0)
    many = [passage(i + 1) for i in range(r.MAX_RECORDS + 1)]
    with pytest.raises(r.RerankError):
        make(FakeClient([])).rerank("q", many)


def test_rerank_enabled_default_off_and_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RERANK", raising=False)
    monkeypatch.setattr(r, "load_dotenv", lambda: False)
    assert r.rerank_enabled() is False
    monkeypatch.setenv("RERANK", "ON")
    assert r.rerank_enabled() is True
    monkeypatch.setenv("RERANK", "off")
    assert r.rerank_enabled() is False
    monkeypatch.setenv("RERANK", "maybe")
    with pytest.raises(r.RerankError):
        r.rerank_enabled()


def test_rerank_candidates_default_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r, "load_dotenv", lambda: False)
    monkeypatch.delenv("RERANK_CANDIDATES", raising=False)
    assert r.rerank_candidates() == 40
    monkeypatch.setenv("RERANK_CANDIDATES", "25")
    assert r.rerank_candidates() == 25
    for bad in ("0", "1001", "abc"):
        monkeypatch.setenv("RERANK_CANDIDATES", bad)
        with pytest.raises(r.RerankError):
            r.rerank_candidates()


def test_load_settings_needs_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r, "load_dotenv", lambda: False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    with pytest.raises(r.RerankError):
        r.load_settings()
    monkeypatch.setenv("GCP_PROJECT_ID", "p")
    monkeypatch.delenv("RERANK_MODEL", raising=False)
    assert r.load_settings().model == r.DEFAULT_MODEL
