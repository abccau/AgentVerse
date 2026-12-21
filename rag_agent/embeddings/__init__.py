"""Embedding generation module backed by local Ollama."""

from .embedding_service import EmbeddingService, EmbeddingServiceError

__all__ = ["EmbeddingService", "EmbeddingServiceError"]
