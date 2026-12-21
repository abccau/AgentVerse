"""REST API tests covering all PRD §9 endpoints and error codes."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_memory_health_endpoint(test_client: TestClient):
    resp = test_client.get("/api/v1/memory/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["database"]["foreign_keys"] is True


def test_conversation_crud_endpoints(test_client: TestClient):
    # Create
    create_resp = test_client.post("/api/v1/conversations", json={"title": "AgentVerse Development"})
    assert create_resp.status_code == 201
    created = create_resp.json()
    sid = created["session_id"]
    assert created["title"] == "AgentVerse Development"
    assert created["created_at"].endswith("Z")

    # List
    list_resp = test_client.get("/api/v1/conversations?limit=10")
    assert list_resp.status_code == 200
    assert any(c["session_id"] == sid for c in list_resp.json()["conversations"])

    # Rename
    patch_resp = test_client.patch(f"/api/v1/conversations/{sid}", json={"title": "RAG Implementation"})
    assert patch_resp.status_code == 200
    assert patch_resp.json()["title"] == "RAG Implementation"

    # Get
    get_resp = test_client.get(f"/api/v1/conversations/{sid}")
    assert get_resp.status_code == 200
    assert get_resp.json()["title"] == "RAG Implementation"
    assert get_resp.json()["messages"] == []

    # Delete
    del_resp = test_client.delete(f"/api/v1/conversations/{sid}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    # Confirm deleted -> 404
    assert test_client.get(f"/api/v1/conversations/{sid}").status_code == 404
    assert test_client.delete(f"/api/v1/conversations/{sid}").status_code == 404
    assert test_client.patch(f"/api/v1/conversations/{sid}", json={"title": "X"}).status_code == 404


def test_query_endpoint_compatibility_memory_and_errors(test_client: TestClient):
    # Empty query -> 400
    assert test_client.post("/api/v1/query", json={"query": "   "}).status_code == 400

    # Unknown session_id -> 404
    unknown = test_client.post("/api/v1/query", json={"session_id": "missing-id", "query": "Hello"})
    assert unknown.status_code == 404

    # Omitted session_id creates a session automatically and returns its ID
    q1 = test_client.post("/api/v1/query", json={"query": "First turn", "request_id": "req-a1"})
    assert q1.status_code == 200
    body1 = q1.json()
    sid = body1["session_id"]
    assert sid
    assert body1["message_id"]
    assert body1["memory"]["history_messages_used"] == 0
    assert body1["memory"]["summary_used"] is False

    # Follow-up with session_id sees prior 2 messages
    q2 = test_client.post("/api/v1/query", json={"session_id": sid, "query": "Second turn", "request_id": "req-a2"})
    assert q2.status_code == 200
    body2 = q2.json()
    assert body2["session_id"] == sid
    assert body2["memory"]["history_messages_used"] == 2

    # Retry with same request_id replays without duplicating messages
    q2_retry = test_client.post("/api/v1/query", json={"session_id": sid, "query": "Second turn", "request_id": "req-a2"})
    assert q2_retry.status_code == 200
    assert q2_retry.json()["replayed"] is True
    assert q2_retry.json()["message_id"] == body2["message_id"]

    # Session detail contains exactly 4 messages (2 turns)
    detail = test_client.get(f"/api/v1/conversations/{sid}").json()
    assert len(detail["messages"]) == 4


def test_invalid_cursor_returns_400(test_client: TestClient):
    resp = test_client.get("/api/v1/conversations?cursor=not-valid-base64!")
    assert resp.status_code == 400
