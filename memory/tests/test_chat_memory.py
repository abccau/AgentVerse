"""Unit and FastAPI integration tests for AgentVerse persistent chat memory."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from common.schemas import (
    OrchestratorResponse,
    Plan,
    PlannerResponse,
    PlanStep,
    StepExecutionResult,
)
from memory import (
    ConversationNotFoundError,
    InvalidConversationError,
    MemoryDatabaseError,
    get_memory_db_path,
    get_memory_service,
    init_memory_db,
    sanitize_metadata,
)


def _sample_plan(request_id: str) -> Plan:
    return Plan(
        request_id=request_id,
        objective="Answer test query",
        steps=[
            PlanStep(
                id="step-1",
                service="research",
                task="Answer query",
                depends_on=[],
            )
        ],
    )


def test_init_creates_parent_directory_and_schema(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "dir" / "memory.db"
    resolved = init_memory_db(db_file)
    assert resolved == db_file.resolve()
    assert db_file.exists()

    conn = sqlite3.connect(str(db_file))
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "conversations" in tables
        assert "messages" in tables
    finally:
        conn.close()


def test_env_var_overrides_database_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    custom_db = tmp_path / "custom_agentverse.db"
    monkeypatch.setenv("AGENTVERSE_MEMORY_DB", str(custom_db))
    assert get_memory_db_path() == custom_db.resolve()


def test_conversation_crud_and_cascade_delete(tmp_path: Path) -> None:
    db_file = tmp_path / "crud.db"
    service = get_memory_service(db_file)
    service.initialize()

    created = service.create_conversation()
    cid = created["id"]
    assert created["title"] == "New Chat Session"
    assert created["message_count"] == 0
    assert created["messages"] == []

    # Save first turn: title should be derived from first user prompt
    first = service.save_exchange(
        conversation_id=cid,
        user_prompt="Explain distributed consensus in simple terms for a new engineer",
        assistant_reply="Distributed consensus lets multiple nodes agree on shared state.",
        request_id="req-1",
        metadata={
            "status": "COMPLETED",
            "target_agent": "research",
            "api_key": "SHOULD_BE_STRIPPED",
            "provenance": {
                "knowledge_basis": "local_model",
                "secret_token": "ALSO_STRIPPED",
            },
        },
    )
    assert first["conversation"]["title"].startswith("Explain distributed consensus")
    assert first["conversation"]["message_count"] == 2
    assert first["assistant_message"]["request_id"] == "req-1"
    stored_meta = json.loads(first["assistant_message"]["metadata_json"])
    assert stored_meta["status"] == "COMPLETED"
    assert "api_key" not in stored_meta
    assert "secret_token" not in stored_meta["provenance"]

    # Second turn must NOT overwrite the title
    first_title = first["conversation"]["title"]
    service.save_exchange(
        conversation_id=cid,
        user_prompt="Give a short example with Raft",
        assistant_reply="Raft elects a leader that replicates log entries.",
        request_id="req-2",
    )

    loaded = service.get_conversation(cid)
    assert loaded["title"] == first_title
    assert [m["role"] for m in loaded["messages"]] == ["user", "assistant", "user", "assistant"]
    assert [m["request_id"] for m in loaded["messages"]] == ["req-1", "req-1", "req-2", "req-2"]

    # Custom title is preserved even when the conversation initially has 0 messages
    custom_conv = service.create_conversation(title="My Custom Title")
    service.save_exchange(
        conversation_id=custom_conv["id"],
        user_prompt="First prompt in custom conversation",
        assistant_reply="Reply here.",
        request_id="req-custom",
    )
    assert service.get_conversation(custom_conv["id"])["title"] == "My Custom Title"

    # Deleting cascades to messages
    assert service.delete_conversation(cid) is True
    with pytest.raises(ConversationNotFoundError):
        service.get_conversation(cid)

    conn = sqlite3.connect(str(db_file))
    try:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (cid,)
        ).fetchone()[0]
        assert remaining == 0
    finally:
        conn.close()


def test_list_orders_newest_activity_first(tmp_path: Path) -> None:
    db_file = tmp_path / "order.db"
    service = get_memory_service(db_file)
    service.initialize()

    c1 = service.create_conversation(title="First")
    c2 = service.create_conversation(title="Second")

    # Add activity to c1 after c2 was created
    service.save_exchange(
        conversation_id=c1["id"],
        user_prompt="Bump first conversation",
        assistant_reply="Updated.",
        request_id="req-bump",
    )

    listed = service.list_conversations()
    assert [c["id"] for c in listed[:2]] == [c1["id"], c2["id"]]


def test_invalid_conversation_id_and_metadata_sanitization() -> None:
    with pytest.raises(InvalidConversationError):
        get_memory_service().get_conversation("bad\x00id")

    sanitized = sanitize_metadata(
        {
            "status": "COMPLETED",
            "password": "secret",
            "headers": {"Authorization": "Bearer abc"},
            "provenance": {"knowledge_basis": "web_evidence", "api_key": "xyz"},
        }
    )
    assert sanitized == {
        "status": "COMPLETED",
        "provenance": {"knowledge_basis": "web_evidence"},
    }


def test_controller_endpoints_and_query_persistence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = tmp_path / "controller_memory.db"
    monkeypatch.setenv("AGENTVERSE_MEMORY_DB", str(db_file))

    import controller.server as server

    async def fake_call_planner(url, payload, trace_events=None, **kwargs):
        req_id = payload["request_id"]
        return PlannerResponse(
            request_id=req_id,
            status="success",
            plan=_sample_plan(req_id),
        )

    async def fake_call_orchestrator(url, payload, trace_events=None, **kwargs):
        req_id = payload["request_id"]
        plan = Plan.model_validate(payload["plan"])
        return OrchestratorResponse(
            request_id=req_id,
            status="success",
            plan=plan,
            step_results=[
                StepExecutionResult(
                    step_id="step-1",
                    service="research",
                    task="Answer query",
                    endpoint="http://127.0.0.1:8003/research/process",
                    status="success",
                    answer=f"Mocked answer for: {payload['query']}",
                    latency_ms=12.5,
                    metadata={"knowledge_basis": "local_model", "web_search_status": "not_needed"},
                )
            ],
            answer=f"Mocked answer for: {payload['query']}",
        )

    monkeypatch.setattr(
        server,
        "get_brain_endpoints",
        lambda base_dir=None: ("http://127.0.0.1:8001/planner/process", "http://127.0.0.1:8001/orchestrator/process"),
    )
    monkeypatch.setattr(server, "call_planner", fake_call_planner)
    monkeypatch.setattr(server, "call_orchestrator", fake_call_orchestrator)

    with TestClient(server.app) as client:
        # Schema initialized on startup
        assert db_file.exists()

        # Initially empty
        resp = client.get("/api/v1/conversations")
        assert resp.status_code == 200
        assert resp.json() == {"conversations": [], "count": 0}

        # Create conversation
        created = client.post("/api/v1/conversations", json={})
        assert created.status_code == 201
        conv_id = created.json()["id"]

        # Turn 1
        q1 = client.post(
            "/api/v1/query",
            json={"query": "What is AgentVerse?", "conversation_id": conv_id},
        )
        assert q1.status_code == 200
        d1 = q1.json()
        assert d1["conversation_id"] == conv_id
        assert d1["history_saved"] is True
        assert d1["history_error"] is None
        assert d1["status"] == "COMPLETED"
        assert d1["final_synthesized_answer"] == "Mocked answer for: What is AgentVerse?"
        assert "trace" in d1 and "provenance" in d1 and "cluster_plan" in d1

        # Turn 2 keeps same conversation_id but new request_id
        q2 = client.post(
            "/api/v1/query",
            json={"query": "How does routing work?", "conversation_id": conv_id},
        )
        assert q2.status_code == 200
        d2 = q2.json()
        assert d2["conversation_id"] == conv_id
        assert d2["request_id"] != d1["request_id"]
        assert d2["history_saved"] is True

        # Load conversation and confirm persisted ordering & request IDs
        loaded = client.get(f"/api/v1/conversations/{conv_id}")
        assert loaded.status_code == 200
        body = loaded.json()
        assert body["title"] == "What is AgentVerse?"
        assert len(body["messages"]) == 4
        assert [m["content"] for m in body["messages"]] == [
            "What is AgentVerse?",
            "Mocked answer for: What is AgentVerse?",
            "How does routing work?",
            "Mocked answer for: How does routing work?",
        ]
        assert body["messages"][0]["request_id"] == d1["request_id"]
        assert body["messages"][2]["request_id"] == d2["request_id"]

        # Simulate storage failure during /api/v1/query: query must still succeed!
        class FailingService:
            def save_exchange(self, **kwargs):
                raise MemoryDatabaseError("disk read-only")

        with monkeypatch.context() as mp:
            mp.setattr(server, "get_memory_service", lambda: FailingService())
            q3 = client.post(
                "/api/v1/query",
                json={"query": "Still answer me", "conversation_id": conv_id},
            )
            assert q3.status_code == 200
            d3 = q3.json()
            assert d3["final_synthesized_answer"] == "Mocked answer for: Still answer me"
            assert d3["history_saved"] is False
            assert "disk read-only" in d3["history_error"]

        deleted = client.delete(f"/api/v1/conversations/{conv_id}")
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "deleted"

        assert client.get(f"/api/v1/conversations/{conv_id}").status_code == 404
        assert client.delete(f"/api/v1/conversations/{conv_id}").status_code == 404
