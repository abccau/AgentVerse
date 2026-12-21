"""Tests for Ollama embedding service validation and error handling."""

from __future__ import annotations

import asyncio
import pytest

from rag_agent.embeddings.embedding_service import (
    EmbeddingService,
    EmbeddingServiceError,
    validate_embedding,
)
from rag_agent.tests.conftest import FakeOllamaServer


def test_validate_embedding_rejects_invalid_vectors():
    with pytest.raises(EmbeddingServiceError):
        validate_embedding([])
    with pytest.raises(EmbeddingServiceError):
        validate_embedding(["a", "b"])
    with pytest.raises(EmbeddingServiceError):
        validate_embedding([0.1, float("nan")])
    with pytest.raises(EmbeddingServiceError):
        validate_embedding([0.0, 0.0, 0.0])
    with pytest.raises(EmbeddingServiceError, match="dimension mismatch"):
        validate_embedding([0.1, 0.2], expected_dim=3)


def test_embed_texts_detects_actual_dimension(fake_ollama: FakeOllamaServer):
    async def run():
        svc = EmbeddingService(
            ollama_url="http://127.0.0.1:11434",
            model="nomic-embed-text",
            batch_size=2,
            transport=fake_ollama.transport,
        )
        vecs = await svc.embed_texts(["access control policy", "leave vacation days", "backup retention"])
        assert len(vecs) == 3
        assert svc.detected_dimension == 16
        assert all(len(v) == 16 for v in vecs)

    asyncio.run(run())


def test_embed_falls_back_to_legacy_endpoint(fake_ollama: FakeOllamaServer):
    async def run():
        fake_ollama.legacy_embed_only = True
        svc = EmbeddingService(
            ollama_url="http://127.0.0.1:11434",
            model="nomic-embed-text",
            transport=fake_ollama.transport,
        )
        vec = await svc.embed_query("password rotation policy")
        assert len(vec) == 16

    asyncio.run(run())


def test_embed_handles_unavailable_model_connect_timeout_and_bad_vector():
    async def run():
        missing_model = FakeOllamaServer(models=["qwen2.5:1.5b"])
        svc = EmbeddingService("http://127.0.0.1:11434", model="nomic-embed-text", transport=missing_model.transport)
        with pytest.raises(EmbeddingServiceError, match="not installed"):
            await svc.embed_query("hello")

        down = FakeOllamaServer()
        down.fail_mode = "connect"
        svc_down = EmbeddingService("http://127.0.0.1:11434", transport=down.transport)
        with pytest.raises(EmbeddingServiceError, match="Unable to connect"):
            await svc_down.embed_query("hello")

        slow = FakeOllamaServer()
        slow.fail_mode = "timeout"
        svc_slow = EmbeddingService("http://127.0.0.1:11434", transport=slow.transport)
        with pytest.raises(EmbeddingServiceError, match="Timed out"):
            await svc_slow.embed_query("hello")

        bad = FakeOllamaServer()
        bad.fail_mode = "bad_vector"
        svc_bad = EmbeddingService("http://127.0.0.1:11434", transport=bad.transport)
        with pytest.raises(EmbeddingServiceError):
            await svc_bad.embed_query("hello")

    asyncio.run(run())
