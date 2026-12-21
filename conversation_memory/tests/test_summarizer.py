"""Unit tests for ConversationSummarizer."""

from __future__ import annotations

from conversation_memory.context_builder import estimate_tokens
from conversation_memory.schemas import MessageRecord
from conversation_memory.summarizer import ConversationSummarizer, build_summary_prompt


def _msg(seq: int, role: str, content: str) -> MessageRecord:
    return MessageRecord(
        message_id=f"m{seq}",
        session_id="s1",
        role=role,
        content=content,
        sequence_number=seq,
        status="completed",
        created_at="2026-12-21T10:00:00.000Z",
    )


def test_summary_prompt_includes_existing_summary_and_new_messages():
    prompt = build_summary_prompt(
        existing_summary="User builds AgentVerse in Python.",
        messages=[_msg(1, "user", "Use SQLite for Phase 1."), _msg(2, "assistant", "Agreed.")],
        max_tokens=400,
    )
    assert "User builds AgentVerse in Python." in prompt
    assert "User: Use SQLite for Phase 1." in prompt
    assert "Assistant: Agreed." in prompt
    assert "400" in prompt


def test_summarizer_strips_think_tags_and_enforces_max_tokens(run_async):
    async def fake_llm(prompt: str) -> str:
        return "<think>Internal reasoning here</think>" + ("Important fact preserved. " * 80)

    summarizer = ConversationSummarizer(summary_max_tokens=80, llm_generate=fake_llm)
    result = run_async(
        summarizer.summarize(
            existing_summary="",
            messages=[_msg(1, "user", "Hello world")],
        )
    )
    assert result is not None
    assert "<think>" not in result
    assert estimate_tokens(result) <= 80


def test_summarizer_returns_none_on_llm_failure(run_async):
    async def broken_llm(prompt: str) -> str:
        raise RuntimeError("Ollama unreachable")

    summarizer = ConversationSummarizer(llm_generate=broken_llm)
    result = run_async(
        summarizer.summarize(
            existing_summary="Keep me",
            messages=[_msg(1, "user", "New turn")],
        )
    )
    assert result is None


def test_summarizer_ignores_mock_llm_output(run_async):
    async def mock_llm(prompt: str) -> str:
        return "[MOCK LLM] response for: ..."

    summarizer = ConversationSummarizer(llm_generate=mock_llm)
    result = run_async(
        summarizer.summarize(
            existing_summary="",
            messages=[_msg(1, "user", "New turn")],
        )
    )
    assert result is None
