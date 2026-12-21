"""Text embeddings through Vertex AI (google-genai), L2-normalised and fixed-length."""

import math
import os
import random
import time
from collections.abc import Callable, Sequence
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field

DEFAULT_MODEL = "gemini-embedding-001"
DEFAULT_LOCATION = "us-central1"
DEFAULT_DIM = 1536
MAX_TEXTS_PER_REQUEST = 250  # embed_content limit in Google's docs
# The API rejects requests over 20,000 tokens; keep headroom for the word-based estimate.
MAX_TOKENS_PER_REQUEST = 15_000
TOKENS_PER_WORD = 1.3
RETRY_DELAYS_SECONDS = (5.0, 15.0, 30.0)


class EmbeddingError(RuntimeError):
    """The embedding service returned something unusable."""


class EmbedSettings(BaseModel):
    project: str = Field(min_length=1)
    location: str = DEFAULT_LOCATION
    model: str = DEFAULT_MODEL
    dim: int = Field(default=DEFAULT_DIM, gt=0)


def load_settings() -> EmbedSettings:
    """Read GCP_PROJECT_ID, EMBED_LOCATION, EMBED_MODEL and EMBED_DIM from the environment."""
    load_dotenv()
    project = os.environ.get("GCP_PROJECT_ID", "").strip()
    if not project:
        raise EmbeddingError("GCP_PROJECT_ID is not set")
    return EmbedSettings(
        project=project,
        location=os.environ.get("EMBED_LOCATION") or DEFAULT_LOCATION,
        model=os.environ.get("EMBED_MODEL") or DEFAULT_MODEL,
        dim=int(os.environ.get("EMBED_DIM") or DEFAULT_DIM),
    )


def make_client(settings: EmbedSettings) -> genai.Client:
    """A Vertex AI client. Uses Application Default Credentials; nothing is called yet."""
    return genai.Client(
        vertexai=True, project=settings.project, location=settings.location
    )


def l2_normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0 or not math.isfinite(norm):
        raise EmbeddingError("embedding has zero or non-finite length")
    return [x / norm for x in vector]


def batches(texts: Sequence[str]) -> list[list[str]]:
    """Split into requests of at most 250 texts and about 15,000 estimated tokens."""
    result: list[list[str]] = []
    current: list[str] = []
    tokens = 0
    for text in texts:
        cost = math.ceil(len(text.split()) * TOKENS_PER_WORD)
        if current and (
            len(current) >= MAX_TEXTS_PER_REQUEST
            or tokens + cost > MAX_TOKENS_PER_REQUEST
        ):
            result.append(current)
            current, tokens = [], 0
        current.append(text)
        tokens += cost
    if current:
        result.append(current)
    return result


class Embedder:
    def __init__(
        self,
        settings: EmbedSettings | None = None,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.settings = settings or load_settings()
        self.client = client if client is not None else make_client(self.settings)
        self._sleep = sleep
        self._rand = rand

    def _call(self, texts: list[str], task_type: str) -> list[list[float]]:
        config = types.EmbedContentConfig(
            task_type=task_type, output_dimensionality=self.settings.dim
        )
        contents: list[Any] = list(texts)  # the SDK's parameter type is invariant
        for delay in (*RETRY_DELAYS_SECONDS, None):
            try:
                response = self.client.models.embed_content(
                    model=self.settings.model, contents=contents, config=config
                )
                break
            except errors.APIError as error:
                code = error.code or 0
                if delay is None or not (code == 429 or code >= 500):
                    raise
                self._sleep(delay * (0.5 + self._rand()))
        embeddings = response.embeddings or []
        if len(embeddings) != len(texts):
            raise EmbeddingError(
                f"expected {len(texts)} embeddings, got {len(embeddings)}"
            )
        vectors: list[list[float]] = []
        for embedding in embeddings:
            values = list(embedding.values or [])
            if len(values) != self.settings.dim:
                raise EmbeddingError(
                    f"expected {self.settings.dim} dimensions, got {len(values)}"
                )
            vectors.append(l2_normalise(values))
        return vectors

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed passages (RETRIEVAL_DOCUMENT), in input order."""
        if any(not text.strip() for text in texts):
            raise ValueError("cannot embed an empty text")
        vectors: list[list[float]] = []
        for batch in batches(texts):
            vectors.extend(self._call(batch, "RETRIEVAL_DOCUMENT"))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        """Embed a search query (RETRIEVAL_QUERY)."""
        if not text.strip():
            raise ValueError("cannot embed an empty text")
        return self._call([text], "RETRIEVAL_QUERY")[0]


def embed_documents(texts: Sequence[str]) -> list[list[float]]:
    return Embedder().embed_documents(texts)


def embed_query(text: str) -> list[float]:
    return Embedder().embed_query(text)
