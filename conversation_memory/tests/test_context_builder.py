"""Unit tests for ContextBuilder, budgeting priority, and prompt formatting."""

from __future__ import annotations

from conversation_memory.context_builder import (
    ContextBuilder,
    estimate_tokens,
    format_prompt_with_memory,
    truncate_to_tokens,
)
from conversation_memory.schemas import MessageRecord


def _msg(seq: int, role: str, content: str, request_id: str | None = None, status: str = "completed") -> MessageRecord:
    return MessageRecord(
        message_id=f"m{seq}",
        session_id="s1",
        role=role,
        content=content,
        sequence_number=seq,
        request_id=request_id or f"r{seq}",
        status=status,
        created_at="2026-12-21T10:00:00.000Z",
    )


def test_context_builder_excludes_current_request_and_failed_messages():
    builder = ContextBuilder(max_context_tokens=4096, max_recent_messages=10)
    msgs = [
        _msg(1, "user", "First question", request_id="r1"),
        _msg(2, "assistant", "First answer", request_id="r1"),
        _msg(3, "user", "Failed question", request_id="r2"),
        _msg(4, "assistant", "error text", request_id="r2", status="failed"),
        _msg(5, "user", "Current query", request_id="r_now"),
    ]
    built = builder.build(
        session_id="s1",
        query="Current query",
        recent_messages=msgs,
        exclude_request_id="r_now",
    )
    contents = [m.content for m in built.history]
    assert contents == ["First question", "First answer", "Failed question"]
    assert "Current query" not in contents
    assert "error text" not in contents


def test_budgeting_priority_preserves_query_evidence_and_recent_messages():
    # Tight budget forces oldest messages and summary to trim while keeping newest turns
    builder = ContextBuilder(max_context_tokens=128, max_recent_messages=10)
    msgs = [
        _msg(1, "user", "Older message " * 30),
        _msg(2, "assistant", "Older reply " * 30),
        _msg(3, "user", "Recent question"),
        _msg(4, "assistant", "Recent answer"),
    ]
    built = builder.build(
        session_id="s1",
        query="Short follow-up",
        recent_messages=msgs,
        conversation_summary="Summary text " * 30,
        summary_through_sequence=2,
        system_instructions="Be concise and helpful.",
        retrieved_evidence="Policy doc: 20 annual leave days.",
    )
    assert [m.content for m in built.history] == ["Recent question", "Recent answer"]
    assert built.trimmed_messages == 2
    assert built.estimated_tokens <= 128
    assert built.summary_truncated or built.conversation_summary == ""


def test_memory_disabled_returns_empty_context():
    builder = ContextBuilder()
    built = builder.build(
        session_id="s1",
        query="Hi",
        recent_messages=[_msg(1, "user", "Secret prior message")],
        conversation_summary="Secret summary",
        memory_enabled=False,
    )
    assert built.memory_enabled is False
    assert built.history == []
    assert built.conversation_summary == ""


def test_format_prompt_with_memory_matches_prd_structure():
    prompt = format_prompt_with_memory(
        query="How can I improve it?",
        history=[
            {"role": "user", "content": "Explain the RAG architecture."},
            {"role": "assistant", "content": "The RAG architecture consists of ingestion and retrieval."},
        ],
        conversation_summary="The user is developing AgentVerse using Python.",
    )
    assert "Conversation summary:\nThe user is developing AgentVerse using Python." in prompt
    assert "Recent conversation:\nUser: Explain the RAG architecture.\nAssistant: The RAG architecture consists of ingestion and retrieval." in prompt
    assert "Current user query:\nHow can I improve it?" in prompt
    # Check ordering: summary -> recent -> current
    assert prompt.index("Conversation summary:") < prompt.index("Recent conversation:") < prompt.index("Current user query:")


def test_truncate_to_tokens_respects_budget():
    long_text = "AgentVerse conversational memory persists chat turns safely. " * 40
    truncated = truncate_to_tokens(long_text, max_tokens=50)
    assert truncated.endswith("…")
    assert estimate_tokens(truncated) <= 50
