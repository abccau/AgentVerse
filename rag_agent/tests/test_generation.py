"""Tests for grounded prompt building and local Ollama LLM generation."""

from __future__ import annotations

import asyncio
import pytest

from rag_agent.generation.llm_service import LLMService, LLMServiceError
from rag_agent.generation.prompt_templates import INSUFFICIENT_INFO_MESSAGE, RAG_SYSTEM_PROMPT
from rag_agent.tests.conftest import FakeOllamaServer


def test_llm_sends_strict_grounding_system_prompt(fake_ollama: FakeOllamaServer):
    async def run():
        svc = LLMService(
            ollama_url="http://127.0.0.1:11434",
            model="qwen2.5:1.5b",
            transport=fake_ollama.transport,
        )
        ans = await svc.generate_grounded_answer(
            query="What is the access policy?",
            formatted_context="[Source 1] Employee_Policy.pdf, Page 4 (score: 0.890)\nConfidential records require approval.",
        )
        assert "Employee_Policy.pdf, Page 4" in ans
        assert len(fake_ollama.captured_chat_requests) == 1
        sent = fake_ollama.captured_chat_requests[0]
        assert sent["model"] == "qwen2.5:1.5b"
        assert sent["messages"][0]["role"] == "system"
        assert sent["messages"][0]["content"] == RAG_SYSTEM_PROMPT
        assert INSUFFICIENT_INFO_MESSAGE in RAG_SYSTEM_PROMPT

    asyncio.run(run())


def test_llm_raises_clean_errors_without_mock_fallback():
    async def run():
        svc_no_ctx = LLMService("http://127.0.0.1:11434")
        with pytest.raises(LLMServiceError, match="without retrieved context"):
            await svc_no_ctx.generate_grounded_answer("q", "")

        empty = FakeOllamaServer()
        empty.fail_mode = "empty_llm"
        svc_empty = LLMService("http://127.0.0.1:11434", transport=empty.transport)
        with pytest.raises(LLMServiceError, match="empty response"):
            await svc_empty.generate_grounded_answer("q", "ctx")

        down = FakeOllamaServer()
        down.fail_mode = "connect"
        svc_down = LLMService("http://127.0.0.1:11434", transport=down.transport)
        with pytest.raises(LLMServiceError, match="Unable to connect"):
            await svc_down.generate_grounded_answer("q", "ctx")

        missing = FakeOllamaServer(models=["nomic-embed-text"])
        svc_missing = LLMService("http://127.0.0.1:11434", model="qwen2.5:1.5b", transport=missing.transport)
        with pytest.raises(LLMServiceError, match="not installed"):
            await svc_missing.generate_grounded_answer("q", "ctx")

    asyncio.run(run())
