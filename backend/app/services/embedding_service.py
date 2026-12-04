"""Gemini Embeddings API integration service using the official google-genai SDK."""

import time
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app.core.config import Settings
from app.core.exceptions import (
    EmbeddingAPIError,
    EmbeddingConfigurationError,
    EmbeddingDimensionMismatchError,
    EmbeddingRateLimitError,
)
from app.core.logging import get_logger
from app.schemas.semantic import CodeChunk

logger = get_logger(__name__)

_MAX_GEMINI_EMBEDDING_DIMENSIONS = 3072


def build_chunk_embedding_text(chunk: CodeChunk) -> str:
    """Build a structured text representation of a CodeChunk for embedding generation."""
    parts = [
        f"File: {chunk.file_path}",
        f"Type: {chunk.chunk_type}",
        f"Symbol: {chunk.qualified_name}",
    ]
    if chunk.docstring:
        parts.append(f"Docstring: {chunk.docstring}")
    if chunk.imports:
        parts.append("Imports:\n" + "\n".join(chunk.imports[:20]))
    parts.append("Code:\n" + chunk.code)
    return "\n\n".join(parts)


def _is_rate_limit_exception(exc: Exception) -> bool:
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code == 429:
        return True
    msg = str(exc).lower()
    return "429" in msg or "rate limit" in msg or "resource_exhausted" in msg or "quota" in msg


def _is_auth_exception(exc: Exception) -> bool:
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code in (401, 403):
        return True
    msg = str(exc).lower()
    return "api key" in msg or "permission_denied" in msg or "unauthenticated" in msg


def _is_retryable_exception(exc: Exception) -> bool:
    if _is_rate_limit_exception(exc):
        return True
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code in (500, 502, 503, 504):
        return True
    msg = str(exc).lower()
    return "timeout" in msg or "timed out" in msg or "temporarily unavailable" in msg


class GeminiEmbeddingService:
    """Generates vector embeddings for Python code chunks and search queries."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client

    def validate_configuration(self) -> None:
        """Verify embedding model dimensions and API key presence before making requests."""
        model = self._settings.GEMINI_EMBEDDING_MODEL.strip()
        dims = self._settings.EMBEDDING_DIMENSIONS

        if not model:
            raise EmbeddingConfigurationError("GEMINI_EMBEDDING_MODEL must not be empty.")

        if model == "gemini-embedding-001" and not (1 <= dims <= _MAX_GEMINI_EMBEDDING_DIMENSIONS):
            raise EmbeddingConfigurationError(
                f"EMBEDDING_DIMENSIONS ({dims}) is incompatible with model '{model}' (must be 1..3072)."
            )

        if self._client is None:
            if self._settings.GEMINI_API_KEY is None:
                raise EmbeddingConfigurationError(
                    "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in backend/.env to enable embeddings."
                )
            if not self._settings.GEMINI_API_KEY.get_secret_value().strip():
                raise EmbeddingConfigurationError("GEMINI_API_KEY must not be blank.")

    def _get_client(self) -> Any:
        self.validate_configuration()
        if self._client is None:
            api_key = self._settings.GEMINI_API_KEY.get_secret_value().strip()  # type: ignore[union-attr]
            self._client = genai.Client(api_key=api_key)
        return self._client

    def _call_embed_api_with_retry(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        client = self._get_client()
        model = self._settings.GEMINI_EMBEDDING_MODEL
        dims = self._settings.EMBEDDING_DIMENSIONS
        max_retries = self._settings.EMBEDDING_MAX_RETRIES

        config = genai_types.EmbedContentConfig(
            task_type=task_type,
            output_dimensionality=dims,
        )

        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                response = client.models.embed_content(
                    model=model,
                    contents=texts,
                    config=config,
                )
                embeddings = getattr(response, "embeddings", None)
                if not embeddings or len(embeddings) != len(texts):
                    raise EmbeddingAPIError(
                        "Gemini Embeddings API returned an unexpected number of embedding vectors."
                    )

                vectors: list[list[float]] = []
                for emb in embeddings:
                    values = list(getattr(emb, "values", []) or [])
                    if len(values) != dims:
                        raise EmbeddingDimensionMismatchError(
                            f"Embedding dimension mismatch: expected {dims}, received {len(values)}."
                        )
                    vectors.append([float(v) for v in values])
                return vectors

            except (EmbeddingDimensionMismatchError, EmbeddingConfigurationError):
                raise
            except (genai_errors.APIError, Exception) as exc:
                last_exc = exc
                if _is_auth_exception(exc):
                    raise EmbeddingConfigurationError(
                        "Gemini API authentication failed. Verify GEMINI_API_KEY."
                    ) from exc

                if attempt < max_retries and _is_retryable_exception(exc):
                    backoff = min(2.0**attempt * 0.5, 8.0)
                    logger.warning(
                        "Retryable Gemini embedding error (attempt %d/%d): %s",
                        attempt + 1,
                        max_retries + 1,
                        type(exc).__name__,
                    )
                    time.sleep(backoff)
                    continue

                if _is_rate_limit_exception(exc):
                    raise EmbeddingRateLimitError(
                        "Gemini Embeddings API rate limit exceeded. Please retry later."
                    ) from exc
                raise EmbeddingAPIError(
                    f"Gemini Embeddings API request failed: {type(exc).__name__}"
                ) from exc

        raise EmbeddingAPIError(f"Gemini Embeddings API failed: {type(last_exc).__name__}")

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
    ) -> list[list[float]]:
        """Embed texts in configured batches while deduplicating identical inputs."""
        if not texts:
            return []

        self.validate_configuration()
        batch_size = self._settings.EMBEDDING_BATCH_SIZE

        unique_texts: list[str] = []
        seen: set[str] = set()
        for text in texts:
            if text not in seen:
                seen.add(text)
                unique_texts.append(text)

        cache: dict[str, list[float]] = {}
        for idx in range(0, len(unique_texts), batch_size):
            batch = unique_texts[idx : idx + batch_size]
            vectors = self._call_embed_api_with_retry(batch, task_type=task_type)
            for item_text, vec in zip(batch, vectors):
                cache[item_text] = vec

        return [cache[text] for text in texts]

    def embed_chunks(self, chunks: list[CodeChunk]) -> list[list[float]]:
        """Generate document-retrieval embeddings for a list of CodeChunk objects."""
        if not chunks:
            return []
        texts = [build_chunk_embedding_text(chunk) for chunk in chunks]
        return self.embed_texts(texts, task_type="RETRIEVAL_DOCUMENT")

    def embed_query(self, query: str) -> list[float]:
        """Generate a query-retrieval embedding for a natural-language search query."""
        cleaned = query.strip()
        if not cleaned:
            raise ValueError("Query must not be empty.")
        vectors = self.embed_texts([cleaned], task_type="RETRIEVAL_QUERY")
        return vectors[0]
