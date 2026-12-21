"""Semantic reranking through the Vertex AI ranking API (Discovery Engine ``RankService``).

The ranker reads the question and each candidate passage and returns the best ``top_n`` in a
new order. It is optional: ``RERANK=on`` turns it on (default off) and ``RERANK_CANDIDATES``
(default 40) sets how many hybrid candidates are sent to it. The location is ``global``.
"""

import os
import random
import time
from collections.abc import Callable, Sequence
from typing import Any

from core.tools import Passage
from dotenv import load_dotenv
from google.api_core import exceptions as gexc
from pydantic import BaseModel, Field

DEFAULT_MODEL = (
    "semantic-ranker-default@latest"  # currently semantic-ranker-default-005
)
LOCATION = "global"
RANKING_CONFIG = "default_ranking_config"
MAX_RECORDS = 1000  # per request, per Google's ranking docs
DEFAULT_CANDIDATES = 40
RETRY_DELAYS_SECONDS = (1.0, 3.0, 10.0)
_RETRYABLE = (
    gexc.TooManyRequests,
    gexc.InternalServerError,
    gexc.BadGateway,
    gexc.ServiceUnavailable,
    gexc.GatewayTimeout,
)


class RerankError(RuntimeError):
    """The ranking service returned something unusable, or the request was invalid."""


class RerankSettings(BaseModel):
    project: str = Field(min_length=1)
    model: str = DEFAULT_MODEL


def load_settings() -> RerankSettings:
    """Read GCP_PROJECT_ID and RERANK_MODEL from the environment."""
    load_dotenv()
    project = os.environ.get("GCP_PROJECT_ID", "").strip()
    if not project:
        raise RerankError("GCP_PROJECT_ID is not set")
    return RerankSettings(
        project=project, model=os.environ.get("RERANK_MODEL") or DEFAULT_MODEL
    )


def rerank_enabled() -> bool:
    """RERANK=on|off. Unset means off; anything else raises."""
    load_dotenv()
    value = os.environ.get("RERANK", "off").strip().lower() or "off"
    if value not in ("on", "off"):
        raise RerankError(f"RERANK must be 'on' or 'off', got {value!r}")
    return value == "on"


def rerank_candidates() -> int:
    """RERANK_CANDIDATES: how many candidates go to the ranker (1..MAX_RECORDS, default 40)."""
    load_dotenv()
    raw = os.environ.get("RERANK_CANDIDATES", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CANDIDATES
    except ValueError as error:
        raise RerankError(
            f"RERANK_CANDIDATES must be an integer, got {raw!r}"
        ) from error
    if not 1 <= value <= MAX_RECORDS:
        raise RerankError(f"RERANK_CANDIDATES must be 1..{MAX_RECORDS}, got {value}")
    return value


def make_client() -> Any:
    """A RankService client. Uses Application Default Credentials; nothing is called yet."""
    from google.cloud import discoveryengine_v1 as de

    return de.RankServiceClient()


class Reranker:
    def __init__(
        self,
        settings: RerankSettings | None = None,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.settings = settings or load_settings()
        self.client = client if client is not None else make_client()
        self._sleep = sleep
        self._rand = rand

    def _config_path(self) -> str:
        return (
            f"projects/{self.settings.project}/locations/{LOCATION}"
            f"/rankingConfigs/{RANKING_CONFIG}"
        )

    def _call(self, request: Any) -> Any:
        for delay in (*RETRY_DELAYS_SECONDS, None):
            try:
                return self.client.rank(request=request)
            except _RETRYABLE:
                if delay is None:
                    raise
                self._sleep(delay * (0.5 + self._rand()))
        raise AssertionError("unreachable")  # pragma: no cover

    def rerank(
        self, question: str, passages: Sequence[Passage], top_n: int = 10
    ) -> list[Passage]:
        """Return up to ``top_n`` of ``passages`` in ranker order, with the ranker's score."""
        if not question.strip():
            raise ValueError("question must not be empty")
        if top_n < 1:
            raise ValueError(f"top_n must be at least 1, got {top_n}")
        if not passages:
            return []
        if len(passages) > MAX_RECORDS:
            raise RerankError(
                f"{len(passages)} passages exceed the {MAX_RECORDS}-record limit"
            )
        from google.cloud import discoveryengine_v1 as de

        by_id = {str(p.passage_id): p for p in passages}
        request = de.RankRequest(
            ranking_config=self._config_path(),
            model=self.settings.model,
            query=question,
            top_n=min(top_n, len(by_id)),
            records=[
                de.RankingRecord(id=pid, title=p.title, content=p.text)
                for pid, p in by_id.items()
            ],
        )
        response = self._call(request)
        ranked: list[Passage] = []
        for record in response.records:
            passage = by_id.get(record.id)
            if passage is None:
                raise RerankError(f"ranker returned unknown record id {record.id!r}")
            ranked.append(passage.model_copy(update={"score": float(record.score)}))
        return ranked


def rerank(
    question: str, passages: Sequence[Passage], top_n: int = 10
) -> list[Passage]:
    return Reranker().rerank(question, passages, top_n)
