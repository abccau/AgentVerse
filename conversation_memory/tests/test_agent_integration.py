"""End-to-end acceptance tests covering all 10 PRD §15 scenarios."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from conversation_memory.config import MemorySettings
from conversation_memory.integration import (
    attach_memory_to_step_context,
    build_context_aware_router_prompt,
    build_rag_prompt_with_memory,
    format_coding_prompt_with_memory,
    format_research_prompt_with_memory,
    rewrite_rag_query_with_history,
)
from conversation_memory.service import ConversationMemoryService


# Test 1 — Basic Recall
def test_acceptance_01_basic_recall(service: ConversationMemoryService, run_async):
    prompts_seen = []

    async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str) -> Tuple[str, Optional[str], Dict[str, Any]]:
        prompt = format_research_prompt_with_memory(q, ctx)
        prompts_seen.append(prompt)
        if "what is my project called" in q.lower() and "AgentVerse" in prompt:
            return "Your project is called AgentVerse.", "general", {}
        return "Got it! I'll remember that your project is called AgentVerse.", "general", {}

    r1 = run_async(service.run_turn("My project is called AgentVerse.", handler=handler))
    r2 = run_async(
        service.run_turn("What is my project called?", session_id=r1["session_id"], handler=handler)
    )
    assert "AgentVerse" in r2["final_synthesized_answer"]
    assert "User: My project is called AgentVerse." in prompts_seen[1]


# Test 2 — Coding Follow-up
def test_acceptance_02_coding_followup(service: ConversationMemoryService, run_async):
    captured = {}

    async def coding_handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        step_ctx = attach_memory_to_step_context({"service": "coding"}, ctx)
        router_prompt = build_context_aware_router_prompt(q, step_ctx)
        coding_prompt = format_coding_prompt_with_memory(q, step_ctx)
        captured[q] = (router_prompt, coding_prompt)
        if "sorting" in q.lower():
            return "def merge_sort(arr): ...", "coding", {}
        return "merge_sort runs in O(n log n) time complexity.", "coding", {}

    r1 = run_async(service.run_turn("Write a Python sorting function.", handler=coding_handler))
    r2 = run_async(
        service.run_turn("What is its time complexity?", session_id=r1["session_id"], handler=coding_handler)
    )
    assert "def merge_sort" in captured["What is its time complexity?"][0]
    assert "def merge_sort" in captured["What is its time complexity?"][1]
    assert "O(n log n)" in r2["final_synthesized_answer"]


# Test 3 — Session Isolation
def test_acceptance_03_session_isolation(service: ConversationMemoryService, run_async):
    async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        history_text = " ".join(m["content"] for m in ctx["history"])
        if "what is my name" in q.lower():
            if "Sanket" in history_text:
                return "Your name is Sanket.", "general", {}
            return "I don't know your name yet.", "general", {}
        return "Nice to meet you!", "general", {}

    session_a = run_async(service.create_session("Session A"))
    session_b = run_async(service.create_session("Session B"))
    run_async(service.run_turn("My name is Sanket.", session_id=session_a.session_id, handler=handler))
    rb = run_async(service.run_turn("What is my name?", session_id=session_b.session_id, handler=handler))
    assert "Sanket" not in rb["final_synthesized_answer"]


# Test 4 — Restart Persistence
def test_acceptance_04_restart_persistence(db_path: str, run_async):
    async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        return f"Seen {len(ctx['history'])} prior messages", "general", {}

    svc1 = ConversationMemoryService(settings=MemorySettings(database_path=db_path))
    s = run_async(svc1.create_session("Across Restart"))
    run_async(svc1.run_turn("Remember: stack is Python + SQLite", session_id=s.session_id, handler=handler))
    run_async(svc1.run_turn("Also using FastAPI", session_id=s.session_id, handler=handler))
    svc1.close()

    # Simulate controller restart with brand new service instance pointing at same DB
    svc2 = ConversationMemoryService(settings=MemorySettings(database_path=db_path))
    try:
        r3 = run_async(svc2.run_turn("What stack am I using?", session_id=s.session_id, handler=handler))
        assert r3["memory"]["history_messages_used"] == 4
        ctx = run_async(svc2.build_context(s.session_id, "Check"))
        assert any("SQLite" in m.content for m in ctx.history)
        assert any("FastAPI" in m.content for m in ctx.history)
    finally:
        svc2.close()


# Test 5 — Agent Switching (Research -> Coding)
def test_acceptance_05_agent_switching(service: ConversationMemoryService, run_async):
    coding_prompts = []

    async def multi_agent_handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        if "research" in q.lower():
            return "Vector databases (like Qdrant) enable fast semantic similarity search.", "research", {}
        prompt = format_coding_prompt_with_memory(q, ctx)
        coding_prompts.append(prompt)
        return "from qdrant_client import QdrantClient ...", "coding", {}

    r1 = run_async(service.run_turn("Research the benefits of vector databases.", handler=multi_agent_handler))
    r2 = run_async(
        service.run_turn(
            "Write Python code demonstrating one of them.",
            session_id=r1["session_id"],
            handler=multi_agent_handler,
        )
    )
    assert "Qdrant" in coding_prompts[0]
    assert "QdrantClient" in r2["final_synthesized_answer"]


# Test 6 — RAG Follow-up
def test_acceptance_06_rag_followup(service: ConversationMemoryService, run_async):
    async def rag_handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        retrieval_q = await rewrite_rag_query_with_history(q, ctx)
        evidence = "[1] employee_handbook.pdf p.12: Annual leave applies to probation employees after 30 days."
        prompt = build_rag_prompt_with_memory(q, evidence, ctx)
        return (
            f"Yes, per [1] employee_handbook.pdf p.12. (retrieval_query={retrieval_q})",
            "rag",
            {"prompt": prompt, "retrieval_query": retrieval_q},
        )

    r1 = run_async(
        service.run_turn("What does the employee handbook say about leave?", handler=rag_handler)
    )
    r2 = run_async(
        service.run_turn(
            "Does that include probation employees?",
            session_id=r1["session_id"],
            handler=rag_handler,
        )
    )
    _, page = run_async(service.get_session_with_messages(r1["session_id"]))
    second_assistant = page.messages[-1]
    assert "employee handbook" in second_assistant.metadata["retrieval_query"].lower()
    assert "NOT authoritative evidence" in second_assistant.metadata["prompt"]
    assert "employee_handbook.pdf" in r2["final_synthesized_answer"]


# Test 7 — Long Conversation
def test_acceptance_07_long_conversation(db_path: str, run_async):
    async def fake_summary(prompt: str) -> str:
        return "Earlier turns covered AgentVerse Phase 1 goals and SQLite schema."

    settings = MemorySettings(
        database_path=db_path,
        max_recent_messages=6,
        summary_trigger_messages=10,
        max_context_tokens=1500,
    )
    svc = ConversationMemoryService(settings=settings, summary_llm_generate=fake_summary)
    try:
        async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
            return f"Reply to {q}", "general", {}

        session = run_async(svc.create_session("Long"))
        for i in range(1, 9):  # 16 messages total
            run_async(svc.run_turn(f"Message turn {i}", session_id=session.session_id, handler=handler))

        reloaded = run_async(svc.get_session(session.session_id))
        assert reloaded.summary
        ctx = run_async(svc.build_context(session.session_id, "Final question"))
        assert len(ctx.history) <= 6
        assert ctx.estimated_tokens <= 1500
        _, full = run_async(svc.get_session_with_messages(session.session_id, limit=50))
        assert len(full.messages) == 16
    finally:
        svc.close()


# Test 8 — Deletion
def test_acceptance_08_deletion(service: ConversationMemoryService, run_async):
    async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        return "Stored reply", "general", {}

    r = run_async(service.run_turn("Sensitive info", handler=handler))
    sid = r["session_id"]
    run_async(service.update_summary(sid, "Sensitive summary", 2))
    run_async(service.delete_session(sid))

    page = run_async(service.list_sessions())
    assert all(c.session_id != sid for c in page.conversations)


# Test 9 — Retry (No Duplicate Messages)
def test_acceptance_09_retry_no_duplicates(service: ConversationMemoryService, run_async):
    async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        return "Single answer", "general", {}

    s = run_async(service.create_session("Retry"))
    first = run_async(service.run_turn("Ping", session_id=s.session_id, request_id="same-id", handler=handler))
    second = run_async(service.run_turn("Ping", session_id=s.session_id, request_id="same-id", handler=handler))
    assert first["message_id"] == second["message_id"]
    assert second["replayed"] is True

    _, page = run_async(service.get_session_with_messages(s.session_id))
    assert len(page.messages) == 2


# Test 10 — Topic Change (RAG query rewrite leaves explicit topic shifts alone)
def test_acceptance_10_topic_change(run_async):
    ctx = {
        "memory_enabled": True,
        "history": [
            {"role": "user", "content": "Explain Python decorators."},
            {"role": "assistant", "content": "Decorators wrap functions to modify behavior."},
        ],
    }
    rewritten = run_async(
        rewrite_rag_query_with_history("Now tell me about the history of the Moon.", ctx)
    )
    assert rewritten == "Now tell me about the history of the Moon."
    assert "decorator" not in rewritten.lower()
