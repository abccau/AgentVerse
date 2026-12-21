"""Grounded answer generation module backed by local Ollama (qwen2.5:1.5b)."""

from .llm_service import LLMService, LLMServiceError
from .prompt_templates import (
    INSUFFICIENT_INFO_MESSAGE,
    RAG_SYSTEM_PROMPT,
    build_grounded_prompt,
)

__all__ = [
    "INSUFFICIENT_INFO_MESSAGE",
    "LLMService",
    "LLMServiceError",
    "RAG_SYSTEM_PROMPT",
    "build_grounded_prompt",
]
