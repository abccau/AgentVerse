"""Service-level tests for ConversationMemoryService."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional, Tuple

import pytest

from conversation_memory.config import MemorySettings
from conversation_memory.schemas import ConversationNotFoundError, EmptyQueryError
from conversation_memory.service import ConversationMemoryService


def test_auto_title_and_unknown_session_error(service: ConversationMemoryService, run_async):
    async def ok_handler(sid: str, q: str, ctx: Dict[str, Any], rid: str) -> Tuple[str, Optional[str], Dict[str, Any]]:
        return "Python!", "general", {}

    res = run_async(
        service.run_turn(
            "My project is called AgentVerse and uses Python",
            handler=ok_handler,
        )
    )
    session = run_async(service.get_session(res["session_id"]))
    assert session.title == "My project is called AgentVerse and uses Python"

    with pytest.raises(ConversationNotFoundError):
        run_async(service.run_turn("Hi", session_id="does-not-exist", handler=ok_handler))

    with pytest.raises(EmptyQueryError):
        run_async(service.run_turn("   ", handler=ok_handler))


def test_retry_idempotency_and_failure_recovery(service: ConversationMemoryService, run_async):
    calls = {"count": 0}

    async def flaky_handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("Worker down")
        return f"Recovered answer #{calls['count']}", "coding", {}

    session = run_async(service.create_session("Retry Flow"))

    # First attempt fails -> user message preserved, assistant marked failed
    with pytest.raises(RuntimeError, match="Worker down"):
        run_async(
            service.run_turn(
                "Write quicksort",
                session_id=session.session_id,
                request_id="req-100",
                handler=flaky_handler,
            )
        )
    _, msg_page = run_async(service.get_session_with_messages(session.session_id))
    assert len(msg_page.messages) == 2
    assert msg_page.messages[0].role == "user"
    assert msg_page.messages[1].status == "failed"

    # Retry with same request_id succeeds -> no duplicate user row, assistant promoted to completed
    res1 = run_async(
        service.run_turn(
            "Write quicksort",
            session_id=session.session_id,
            request_id="req-100",
            handler=flaky_handler,
        )
    )
    assert res1["replayed"] is False
    assert res1["final_synthesized_answer"] == "Recovered answer #2"

    # Repeating completed request_id replays stored response without calling handler again
    res2 = run_async(
        service.run_turn(
            "Write quicksort",
            session_id=session.session_id,
            request_id="req-100",
            handler=flaky_handler,
        )
    )
    assert res2["replayed"] is True
    assert res2["message_id"] == res1["message_id"]
    assert calls["count"] == 2

    _, final_page = run_async(service.get_session_with_messages(session.session_id))
    assert len(final_page.messages) == 2
    assert final_page.messages[1].status == "completed"


def test_rolling_summarization_and_failure_resilience(db_path: str, run_async):
    summary_calls = []

    async def fake_summarizer(prompt: str) -> str:
        summary_calls.append(prompt)
        return "Summary: user discussed AgentVerse Python architecture and SQLite storage."

    settings = MemorySettings(
        database_path=db_path,
        max_recent_messages=4,
        summary_trigger_messages=8,
        summary_enabled=True,
    )
    svc = ConversationMemoryService(settings=settings, summary_llm_generate=fake_summarizer)
    try:
        async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
            return f"Answer for {q}", "research", {}

        session = run_async(svc.create_session("Long Chat"))
        for i in range(1, 6):  # 5 turns = 10 messages (> trigger 8, recent window 4)
            run_async(svc.run_turn(f"Turn {i}", session_id=session.session_id, handler=handler))

        assert len(summary_calls) >= 1
        updated = run_async(svc.get_session(session.session_id))
        assert "AgentVerse Python architecture" in updated.summary
        assert updated.summary_through_sequence == 6  # Messages 1..6 summarized, 7..10 kept recent

        # Original messages remain fully intact for chat display
        _, all_msgs = run_async(svc.get_session_with_messages(session.session_id, limit=50))
        assert len(all_msgs.messages) == 10

        # Context for next turn includes summary AND latest 4 completed messages
        ctx = run_async(svc.build_context(session.session_id, "Turn 6"))
        assert ctx.conversation_summary == updated.summary
        assert len(ctx.history) == 4
        assert ctx.history[0].content == "Turn 4"
    finally:
        svc.close()

    # Failure resilience: summarizer throws, turns still succeed with bounded recent history
    async def broken_summarizer(prompt: str) -> str:
        raise RuntimeError("Ollama offline")

    svc2 = ConversationMemoryService(settings=settings, summary_llm_generate=broken_summarizer)
    try:
        async def handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
            return f"OK {q}", "general", {}

        s2 = run_async(svc2.create_session("Resilience"))
        for i in range(1, 6):
            r = run_async(svc2.run_turn(f"Q{i}", session_id=s2.session_id, handler=handler))
            assert r["status"] == "COMPLETED"
            assert r["memory"]["summary_updated"] is False
        ctx2 = run_async(svc2.build_context(s2.session_id, "Q6"))
        assert len(ctx2.history) == 4
    finally:
        svc2.close()


def test_concurrent_turns_in_same_session_are_serialized(service: ConversationMemoryService, run_async):
    async def run_scenario():
        session = await service.create_session("Concurrent")
        execution_order = []

        async def slow_handler(sid: str, q: str, ctx: Dict[str, Any], rid: str):
            execution_order.append(f"start:{q}:hist={len(ctx['history'])}")
            await asyncio.sleep(0.03)
            execution_order.append(f"end:{q}")
            return f"done:{q}", "general", {}

        t1 = asyncio.create_task(service.run_turn("first", session_id=session.session_id, handler=slow_handler))
        await asyncio.sleep(0.005)
        t2 = asyncio.create_task(service.run_turn("second", session_id=session.session_id, handler=slow_handler))
        await asyncio.gather(t1, t2)

        # Second turn must wait until first turn finishes and see both messages from turn 1
        assert execution_order[0] == "start:first:hist=0"
        assert execution_order[1] == "end:first"
        assert execution_order[2] == "start:second:hist=2"
        assert execution_order[3] == "end:second"

    run_async(run_scenario())
