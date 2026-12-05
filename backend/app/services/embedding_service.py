import logging
import math
from typing import Protocol

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

_PLACEHOLDER_PREFIXES = ("replace-with-", "change-me-", "your-")


class EmbeddingError(Exception):
    """Base error raised when embedding generation or validation fails."""


class EmbeddingConfigurationError(EmbeddingError):
    """Raised when the configured embedding provider or API key is missing/invalid."""


class EmbeddingTimeoutError(EmbeddingError):
    """Raised when an embedding provider request exceeds configured timeouts."""


class EmbeddingRateLimitError(EmbeddingError):
    """Raised when the upstream embedding provider rejects requests with HTTP 429."""


class EmbeddingProviderError(EmbeddingError):
    """Raised when the upstream embedding provider returns a transport or server error."""


class EmbeddingValidationError(EmbeddingError):
    """Raised when the upstream embedding payload violates dimension or numeric checks."""


class EmbeddingProvider(Protocol):
    """Provider-agnostic interface for generating dense text embeddings."""

    provider_name: str
    model_name: str
    model_version: str
    dimensions: int

    async def embed_text(self, text: str) -> list[float]:
        """Generate and validate a dense embedding vector for `text`."""
        ...


def validate_embedding_vector(vector: object, *, expected_dimensions: int) -> list[float]:
    """Validate that an embedding vector has exact dimensions and finite numeric elements."""
    if not isinstance(vector, list):
        raise EmbeddingValidationError("Embedding response vector must be a list")
    if len(vector) != expected_dimensions:
        raise EmbeddingValidationError(
            f"Embedding dimension mismatch: expected {expected_dimensions}, got {len(vector)}"
        )

    validated: list[float] = []
    for item in vector:
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise EmbeddingValidationError("Embedding vector contains non-numeric values")
        num = float(item)
        if not math.isfinite(num):
            raise EmbeddingValidationError("Embedding vector contains non-finite numeric values")
        validated.append(num)
    return validated


class OpenAIEmbeddingProvider:
    """Asynchronous OpenAI `/v1/embeddings` implementation using `httpx.AsyncClient`."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        model_version: str,
        dimensions: int,
        base_url: str = "https://api.openai.com/v1",
        connect_timeout: float = 5.0,
        read_timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.provider_name = "openai"
        self.model_name = model
        self.model_version = model_version
        self.dimensions = dimensions
        self._api_key = api_key.strip() if api_key else ""
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(
            connect=connect_timeout,
            read=read_timeout,
            write=10.0,
            pool=5.0,
        )
        self._transport = transport

    async def embed_text(self, text: str) -> list[float]:
        """Call OpenAI embeddings API with explicit timeouts and strict vector validation."""
        if not self._api_key or self._api_key.startswith(_PLACEHOLDER_PREFIXES):
            raise EmbeddingConfigurationError("Embedding API key is not configured")

        url = f"{self._base_url}/embeddings"
        payload = {
            "input": text,
            "model": self.model_name,
            "dimensions": self.dimensions,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning(
                "Embedding request timed out provider=%s model=%s",
                self.provider_name,
                self.model_name,
            )
            raise EmbeddingTimeoutError("Embedding provider request timed out") from exc
        except httpx.RequestError as exc:
            logger.warning(
                "Embedding request transport failure provider=%s model=%s error_type=%s",
                self.provider_name,
                self.model_name,
                type(exc).__name__,
            )
            raise EmbeddingProviderError("Embedding provider transport error") from exc

        if response.status_code == 429:
            logger.warning(
                "Embedding provider rate-limited provider=%s model=%s",
                self.provider_name,
                self.model_name,
            )
            raise EmbeddingRateLimitError("Embedding provider rate limit exceeded")

        if response.status_code >= 400:
            logger.warning(
                "Embedding provider returned HTTP %s provider=%s model=%s",
                response.status_code,
                self.provider_name,
                self.model_name,
            )
            raise EmbeddingProviderError(
                f"Embedding provider returned error status {response.status_code}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise EmbeddingValidationError("Embedding provider returned invalid JSON") from exc

        if not isinstance(body, dict) or not isinstance(body.get("data"), list) or not body["data"]:
            raise EmbeddingValidationError("Embedding provider response missing data list")

        first = body["data"][0]
        if not isinstance(first, dict) or "embedding" not in first:
            raise EmbeddingValidationError("Embedding provider response missing embedding vector")

        return validate_embedding_vector(
            first["embedding"],
            expected_dimensions=self.dimensions,
        )


def get_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Instantiate the configured embedding provider from `Settings`."""
    provider_name = settings.EMBEDDING_PROVIDER.strip().lower()
    if provider_name == "openai":
        raw_api_key = (
            settings.EMBEDDING_API_KEY.get_secret_value()
            if settings.EMBEDDING_API_KEY is not None
            else None
        )
        return OpenAIEmbeddingProvider(
            api_key=raw_api_key,
            model=settings.EMBEDDING_MODEL,
            model_version=settings.EMBEDDING_MODEL_VERSION,
            dimensions=settings.EMBEDDING_DIMENSIONS,
            base_url=settings.EMBEDDING_BASE_URL,
            connect_timeout=settings.EMBEDDING_CONNECT_TIMEOUT_SECONDS,
            read_timeout=settings.EMBEDDING_READ_TIMEOUT_SECONDS,
        )
    raise EmbeddingConfigurationError(
        f"Unsupported embedding provider: {settings.EMBEDDING_PROVIDER}"
    )
