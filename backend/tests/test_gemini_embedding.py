"""Unit tests for the Google Gemini embedding provider.

All tests use an injected fake GenAI client — no network access and no API key
required. A separate opt-in live test runs only when GEMINI_API_KEY is set.
"""

import logging
import math
import os
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from google.genai import errors as genai_errors

from app.core.config import Settings
from app.services.embedding_service import (
    EmbeddingConfigurationError,
    EmbeddingProviderError,
    EmbeddingRateLimitError,
    EmbeddingTimeoutError,
    EmbeddingValidationError,
    GeminiEmbeddingProvider,
    get_embedding_provider,
)

SECRET_KEY = "gemini-test-secret-do-not-leak"
DIMENSIONS = 1536


def _ok_vector() -> list[float]:
    return [0.001 * (idx % 7) for idx in range(DIMENSIONS)]


def _response(values: Any = None, *, embeddings: Any = "default") -> Any:
    if embeddings == "default":
        embeddings = [SimpleNamespace(values=_ok_vector() if values is None else values)]
    return SimpleNamespace(embeddings=embeddings)


class FakeEmbedModels:
    """Stand-in for `client.aio.models` recording embed_content calls."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def embed_content(self, *, model: str, contents: str, config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        return await self._handler(model=model, contents=contents, config=config)


class FakeGenAIClient:
    """Stand-in for `google.genai.Client` exposing the async models surface."""

    def __init__(self, handler: Any) -> None:
        self.aio = SimpleNamespace(models=FakeEmbedModels(handler))


def _provider(handler: Any, **overrides: Any) -> tuple[GeminiEmbeddingProvider, FakeGenAIClient]:
    client = FakeGenAIClient(handler)
    kwargs: dict[str, Any] = {
        "api_key": SECRET_KEY,
        "model": "gemini-embedding-001",
        "model_version": "1",
        "dimensions": DIMENSIONS,
        "client": client,
    }
    kwargs.update(overrides)
    return GeminiEmbeddingProvider(**kwargs), client


async def _ok_handler(**_: Any) -> Any:
    return _response()


async def test_gemini_provider_success_and_task_types() -> None:
    provider, client = _provider(_ok_handler)

    doc_vector = await provider.embed_text("store this memory", task_type="document")
    assert len(doc_vector) == DIMENSIONS
    assert all(isinstance(v, float) and math.isfinite(v) for v in doc_vector)

    query_vector = await provider.embed_text("find related memories", task_type="query")
    assert len(query_vector) == DIMENSIONS

    assert len(client.aio.models.calls) == 2
    doc_call, query_call = client.aio.models.calls
    assert doc_call["model"] == "gemini-embedding-001"
    assert doc_call["contents"] == "store this memory"
    assert doc_call["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert doc_call["config"].output_dimensionality == DIMENSIONS
    assert query_call["config"].task_type == "RETRIEVAL_QUERY"

    # Provider identity participates in embedding compatibility checks.
    assert provider.provider_name == "gemini"
    assert provider.model_name == "gemini-embedding-001"
    assert provider.model_version == "1"
    assert provider.dimensions == DIMENSIONS


async def test_gemini_provider_rejects_missing_or_placeholder_key() -> None:
    for bad_key in (None, "", "   ", "replace-with-gemini-key"):
        provider = GeminiEmbeddingProvider(
            api_key=bad_key,
            model="gemini-embedding-001",
            model_version="1",
            dimensions=DIMENSIONS,
            client=FakeGenAIClient(_ok_handler),
        )
        with pytest.raises(EmbeddingConfigurationError):
            await provider.embed_text("hello")


async def test_gemini_provider_rejects_unsupported_task_type() -> None:
    provider, _ = _provider(_ok_handler)
    with pytest.raises(EmbeddingConfigurationError):
        await provider.embed_text("hello", task_type="bogus")  # type: ignore[arg-type]


async def test_gemini_provider_rate_limit_mapping() -> None:
    async def handler(**_: Any) -> Any:
        raise genai_errors.ClientError(429, {"error": {"code": 429, "message": "quota"}})

    provider, _ = _provider(handler)
    with pytest.raises(EmbeddingRateLimitError):
        await provider.embed_text("hello")


async def test_gemini_provider_server_and_client_error_mapping() -> None:
    cases = (
        (500, genai_errors.ServerError),
        (503, genai_errors.ServerError),
        (400, genai_errors.ClientError),
        (403, genai_errors.ClientError),
    )
    for code, exc_cls in cases:

        async def handler(code=code, exc_cls=exc_cls, **_: Any) -> Any:
            raise exc_cls(code, {"error": {"code": code, "message": "boom"}})

        provider, _ = _provider(handler)
        with pytest.raises(EmbeddingProviderError):
            await provider.embed_text("hello")


async def test_gemini_provider_timeout_and_transport_mapping() -> None:
    async def timeout_handler(**_: Any) -> Any:
        raise httpx2.ReadTimeout("timed out")

    provider, _ = _provider(timeout_handler)
    with pytest.raises(EmbeddingTimeoutError):
        await provider.embed_text("hello")

    async def connect_handler(**_: Any) -> Any:
        raise httpx2.ConnectError("connection refused")

    provider, _ = _provider(connect_handler)
    with pytest.raises(EmbeddingProviderError):
        await provider.embed_text("hello")


async def test_gemini_provider_malformed_responses() -> None:
    malformed_payloads: list[Any] = [
        _response(embeddings=None),
        _response(embeddings=[]),
        _response(embeddings=[SimpleNamespace(values=None)]),
        _response(embeddings=[SimpleNamespace()]),  # no `values` attribute
        _response(values=[0.1] * 768),  # wrong dimensions
        _response(values=[True] + [0.1] * (DIMENSIONS - 1)),  # bool element
        _response(values=[math.nan] + [0.0] * (DIMENSIONS - 1)),  # NaN
        _response(values=[math.inf] + [0.0] * (DIMENSIONS - 1)),  # infinity
        _response(values=["not-a-number"] * DIMENSIONS),  # non-numeric
        _response(values="not-a-list"),
    ]
    for payload in malformed_payloads:

        async def handler(payload=payload, **_: Any) -> Any:
            return payload

        provider, _ = _provider(handler)
        with pytest.raises(EmbeddingValidationError):
            await provider.embed_text("hello")


async def test_gemini_provider_does_not_leak_secrets_or_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    async def handler(**_: Any) -> Any:
        raise genai_errors.ServerError(500, {"error": {"message": "internal"}})

    provider, _ = _provider(handler)
    with pytest.raises(EmbeddingProviderError):
        await provider.embed_text("sensitive memory content xyz")

    assert SECRET_KEY not in caplog.text
    assert "sensitive memory content" not in caplog.text


def test_get_embedding_provider_selects_gemini() -> None:
    settings = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://u:p@localhost:5432/cv",
        ENVIRONMENT="test",
        EMBEDDING_PROVIDER="gemini",
        EMBEDDING_MODEL="gemini-embedding-001",
        EMBEDDING_MODEL_VERSION="1",
        EMBEDDING_DIMENSIONS=1536,
        EMBEDDING_API_KEY=SECRET_KEY,
    )
    provider = get_embedding_provider(settings)
    assert isinstance(provider, GeminiEmbeddingProvider)
    assert provider.provider_name == "gemini"
    assert provider.model_name == "gemini-embedding-001"
    assert provider.model_version == "1"
    assert provider.dimensions == 1536


def test_get_embedding_provider_still_supports_openai() -> None:
    from app.services.embedding_service import OpenAIEmbeddingProvider

    settings = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://u:p@localhost:5432/cv",
        ENVIRONMENT="test",
        EMBEDDING_PROVIDER="openai",
        EMBEDDING_API_KEY=SECRET_KEY,
    )
    provider = get_embedding_provider(settings)
    assert isinstance(provider, OpenAIEmbeddingProvider)
    assert provider.provider_name == "openai"


@pytest.mark.skipif(
    not os.environ.get("GEMINI_API_KEY"),
    reason="GEMINI_API_KEY not set; skipping opt-in live Gemini embedding test",
)
async def test_gemini_live_embedding_smoke() -> None:
    """Opt-in live check against the real Gemini API. Requires GEMINI_API_KEY."""
    provider = GeminiEmbeddingProvider(
        api_key=os.environ["GEMINI_API_KEY"],
        model=os.environ.get("EMBEDDING_MODEL", "gemini-embedding-001"),
        model_version=os.environ.get("EMBEDDING_MODEL_VERSION", "1"),
        dimensions=int(os.environ.get("EMBEDDING_DIMENSIONS", "1536")),
    )
    vector = await provider.embed_text(
        "ContextVault live embedding smoke test", task_type="document"
    )
    assert len(vector) == provider.dimensions
    assert all(math.isfinite(v) for v in vector)
