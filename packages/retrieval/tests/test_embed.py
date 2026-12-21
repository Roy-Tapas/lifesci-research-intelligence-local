"""Tests for retrieval.embed. A fake client stands in for Vertex AI: no network, no cost."""

import math
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors
from retrieval import embed as e

DIM = 8


def settings(dim: int = DIM) -> e.EmbedSettings:
    return e.EmbedSettings(project="p", dim=dim)


def api_error(code: int) -> errors.APIError:
    return errors.APIError(code, {"error": {"message": "x", "status": "S"}})


class FakeModels:
    def __init__(self, dim: int = DIM, failures: list[Exception] | None = None) -> None:
        self.dim = dim
        self.failures = list(failures or [])
        self.calls: list[dict[str, Any]] = []

    def embed_content(self, *, model: str, contents: list[str], config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.failures:
            raise self.failures.pop(0)
        return SimpleNamespace(
            embeddings=[
                SimpleNamespace(values=[3.0 * (i + 1)] + [4.0] * (self.dim - 1))
                for i, _ in enumerate(contents)
            ]
        )


def make(
    models: FakeModels, sleeps: list[float] | None = None, dim: int = DIM
) -> e.Embedder:
    log = sleeps if sleeps is not None else []
    return e.Embedder(
        settings(dim),
        client=SimpleNamespace(models=models),
        sleep=log.append,
        rand=lambda: 0.5,
    )


def test_vectors_are_unit_length_and_right_size() -> None:
    (vector,) = make(FakeModels()).embed_documents(["a b"])
    assert len(vector) == DIM
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0)


def test_task_types_model_and_dimension_are_passed() -> None:
    models = FakeModels()
    embedder = make(models)
    embedder.embed_documents(["doc"])
    embedder.embed_query("q")
    doc, query = models.calls
    assert doc["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert query["config"].task_type == "RETRIEVAL_QUERY"
    assert doc["config"].output_dimensionality == DIM
    assert doc["model"] == e.DEFAULT_MODEL


def test_wrong_length_fails() -> None:
    with pytest.raises(e.EmbeddingError, match="dimensions"):
        make(FakeModels(dim=DIM + 1)).embed_query("q")


def test_wrong_count_fails() -> None:
    models = FakeModels()
    models.embed_content = lambda **_: SimpleNamespace(embeddings=[])  # type: ignore[method-assign]
    with pytest.raises(e.EmbeddingError, match="expected 1"):
        make(models).embed_query("q")


def test_zero_vector_fails() -> None:
    with pytest.raises(e.EmbeddingError):
        e.l2_normalise([0.0, 0.0])


def test_batches_by_text_count_keeps_order() -> None:
    texts = [f"t{i}" for i in range(e.MAX_TEXTS_PER_REQUEST * 2 + 1)]
    parts = e.batches(texts)
    assert [len(p) for p in parts] == [250, 250, 1]
    assert [t for p in parts for t in p] == texts


def test_batches_by_token_budget() -> None:
    text = " ".join(["w"] * 1000)  # 1300 estimated tokens
    parts = e.batches([text] * 20)
    assert all(len(p) <= 11 for p in parts)
    assert sum(len(p) for p in parts) == 20
    assert len(parts) == 2


def test_embed_documents_batches_requests_and_preserves_order() -> None:
    models = FakeModels()
    texts = [f"t{i}" for i in range(300)]
    vectors = make(models).embed_documents(texts)
    assert len(vectors) == 300
    assert [len(c["contents"]) for c in models.calls] == [250, 50]


def test_empty_input_and_blank_text() -> None:
    models = FakeModels()
    embedder = make(models)
    assert embedder.embed_documents([]) == []
    assert models.calls == []
    with pytest.raises(ValueError):
        embedder.embed_documents(["ok", "  "])
    with pytest.raises(ValueError):
        embedder.embed_query("")


@pytest.mark.parametrize("code", [429, 500, 503])
def test_retries_then_succeeds(code: int) -> None:
    models = FakeModels(failures=[api_error(code), api_error(code)])
    sleeps: list[float] = []
    assert len(make(models, sleeps).embed_query("q")) == DIM
    assert sleeps == [5.0, 15.0]
    assert len(models.calls) == 3


def test_gives_up_after_last_delay() -> None:
    models = FakeModels(failures=[api_error(503)] * 4)
    sleeps: list[float] = []
    with pytest.raises(errors.APIError):
        make(models, sleeps).embed_query("q")
    assert sleeps == [5.0, 15.0, 30.0]
    assert len(models.calls) == 4


def test_no_retry_on_client_error() -> None:
    models = FakeModels(failures=[api_error(400)])
    sleeps: list[float] = []
    with pytest.raises(errors.APIError):
        make(models, sleeps).embed_query("q")
    assert sleeps == [] and len(models.calls) == 1


def test_load_settings_defaults_and_required_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(e, "load_dotenv", lambda: None)
    for name in ("GCP_PROJECT_ID", "EMBED_LOCATION", "EMBED_MODEL", "EMBED_DIM"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(e.EmbeddingError, match="GCP_PROJECT_ID"):
        e.load_settings()
    monkeypatch.setenv("GCP_PROJECT_ID", "proj")
    s = e.load_settings()
    assert (s.project, s.location, s.model, s.dim) == (
        "proj",
        "us-central1",
        "gemini-embedding-001",
        1536,
    )
    monkeypatch.setenv("EMBED_DIM", "768")
    monkeypatch.setenv("EMBED_LOCATION", "europe-west4")
    assert (e.load_settings().dim, e.load_settings().location) == (768, "europe-west4")


def test_make_client_uses_vertex(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(e.genai, "Client", lambda **kw: seen.update(kw) or "client")
    assert e.make_client(settings()) == "client"
    assert seen == {"vertexai": True, "project": "p", "location": "us-central1"}


def test_module_functions_build_an_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    models = FakeModels()
    monkeypatch.setattr(e, "load_settings", lambda: settings())
    monkeypatch.setattr(e, "make_client", lambda s: SimpleNamespace(models=models))
    assert len(e.embed_query("q")) == DIM
    assert len(e.embed_documents(["a", "b"])) == 2
