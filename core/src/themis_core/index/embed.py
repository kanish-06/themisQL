"""Embedding client protocol and implementations for schema indexing (M4).

Provides an injectable `EmbeddingClient` protocol with a deterministic
local/test implementation (`DeterministicHashEmbedder`) and an optional
OpenAI-compatible/Gemini adapter for production use.
"""

from __future__ import annotations

import hashlib
import os
from typing import Any, Protocol

import httpx

from themis_core.index.schema import EMBEDDING_DIM


class EmbeddingClient(Protocol):
    """Protocol for embedding clients used in schema indexing."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return embeddings for a batch of texts.

        Each embedding must be a list of floats of length EMBEDDING_DIM.
        """
        ...

    @property
    def dimension(self) -> int:
        """Return the embedding dimension."""
        ...


class DeterministicHashEmbedder:
    """Deterministic local embedder using SHA-256 hashing.

    Produces reproducible embeddings without any external dependencies.
    Used for tests and offline development. Not semantically meaningful
    but deterministic and dimensionally correct.
    """

    def __init__(
        self, *, dimension: int = EMBEDDING_DIM, seed: str = "themisql-schema-index"
    ) -> None:
        if dimension <= 0:
            raise ValueError("dimension must be positive")
        self._dimension = dimension
        self._seed = seed.encode("utf-8")

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Generate deterministic embeddings from text hashes."""
        embeddings: list[list[float]] = []
        for text in texts:
            # Hash the text with a fixed seed
            hasher = hashlib.shake_256()
            hasher.update(self._seed)
            hasher.update(text.encode("utf-8"))
            # Extract bytes and normalize to [-1, 1] floats
            raw_bytes = hasher.digest(self._dimension * 4)  # 4 bytes per float32
            embedding = []
            for i in range(self._dimension):
                chunk = raw_bytes[i * 4 : (i + 1) * 4]
                if len(chunk) == 4:
                    # Interpret as little-endian float32 bits, normalize
                    val = int.from_bytes(chunk, "little", signed=False)
                    # Convert to float in [-1, 1] range
                    normalized = (val / 2**32) * 2 - 1
                    embedding.append(normalized)
                else:
                    embedding.append(0.0)
            embeddings.append(embedding)
        return embeddings


class OpenAICompatibleEmbedder:
    """OpenAI-compatible embedding client (e.g., Gemini, OpenAI, local servers).

    Requires OPENAI_API_KEY (or GEMINI_API_KEY), OPENAI_BASE_URL, and
    OPENAI_EMBEDDING_MODEL environment variables.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        dimension: int = EMBEDDING_DIM,
        timeout_seconds: float = 30.0,
        max_batch_size: int = 100,
    ) -> None:
        self._api_key = (
            api_key or os.environ.get("OPENAI_API_KEY") or os.environ.get("GEMINI_API_KEY")
        )
        self._base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self._model = model or os.environ.get("OPENAI_EMBEDDING_MODEL") or "text-embedding-3-small"
        self._dimension = dimension
        self._timeout = timeout_seconds
        self._max_batch_size = max_batch_size

        if not self._api_key:
            raise ValueError(
                "OpenAICompatibleEmbedder requires api_key via argument or "
                "OPENAI_API_KEY/GEMINI_API_KEY environment variable"
            )

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []

        all_embeddings: list[list[float]] = []

        # Process in batches
        for i in range(0, len(texts), self._max_batch_size):
            batch = texts[i : i + self._max_batch_size]
            embeddings = self._embed_batch(batch)
            all_embeddings.extend(embeddings)

        return all_embeddings

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        url = f"{self._base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._model,
            "input": texts,
            "dimensions": self._dimension,
        }

        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()

        embeddings = []
        for item in data.get("data", []):
            embedding = item.get("embedding", [])
            if len(embedding) != self._dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {self._dimension}, "
                    f"got {len(embedding)}"
                )
            embeddings.append(embedding)

        if len(embeddings) != len(texts):
            raise ValueError(f"Embedding count mismatch: {len(embeddings)} != {len(texts)}")

        return embeddings


def create_embedding_client(
    *,
    provider: str = "deterministic",
    **kwargs: Any,
) -> EmbeddingClient:
    """Factory function to create an embedding client.

    Args:
        provider: "deterministic" (default, for tests/offline) or "openai_compatible"
        **kwargs: Passed to the client constructor

    Returns:
        An EmbeddingClient instance
    """
    if provider == "deterministic":
        return DeterministicHashEmbedder(**kwargs)
    elif provider == "openai_compatible":
        return OpenAICompatibleEmbedder(**kwargs)
    else:
        raise ValueError(f"Unknown embedding provider: {provider}")
