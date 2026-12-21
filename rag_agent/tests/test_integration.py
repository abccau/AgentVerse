"""End-to-end integration tests covering all 12 AgentVerse RAG validation scenarios."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common.schemas import QueryRequest
from rag_agent.agent import RAGAgent
from rag_agent.api.routes import get_rag_agent, router as rag_router
from rag_agent.config import RAGSettings, is_private_or_local_url
from rag_agent.embeddings.embedding_service import EmbeddingService
from rag_agent.generation.llm_service import LLMService
from rag_agent.generation.prompt_templates import INSUFFICIENT_INFO_MESSAGE
from rag_agent.tests.conftest import (
    FakeOllamaServer,
    FakeQdrantServer,
    make_docx_bytes,
    make_pdf_bytes,
)
from rag_agent.vector_store.qdrant_client import QdrantVectorStore


def _build_agent(
    settings: RAGSettings,
    ollama: FakeOllamaServer,
    qdrant: FakeQdrantServer,
) -> RAGAgent:
    return RAGAgent(
        settings=settings,
        embedding_service=EmbeddingService(
            ollama_url=settings.resolved_ollama_url,
            model=settings.embedding_model,
            transport=ollama.transport,
        ),
        vector_store=QdrantVectorStore(
            url=settings.resolved_qdrant_url,
            collection_name=settings.qdrant_collection,
            transport=qdrant.transport,
        ),
        llm_service=LLMService(
            ollama_url=settings.resolved_ollama_url,
            model=settings.llm_model,
            transport=ollama.transport,
        ),
    )


def _build_test_app(agent: RAGAgent) -> FastAPI:
    app = FastAPI()
    app.include_router(rag_router)
    app.dependency_overrides[get_rag_agent] = lambda: agent
    return app


def test_private_network_enforcement():
    assert is_private_or_local_url("http://localhost:11434") is True
    assert is_private_or_local_url("http://10.111.219.48:6333") is True
    assert is_private_or_local_url("http://192.168.1.25:6333") is True
    assert is_private_or_local_url("https://api.openai.com/v1") is False
    assert is_private_or_local_url("https://generativelanguage.googleapis.com") is False

    bad = RAGSettings(ollama_url="https://api.openai.com", enforce_private_network=True)
    with pytest.raises(ValueError, match="Privacy policy violation"):
        bad.validate_network_endpoints()


def test_full_end_to_end_rag_pipeline(
    rag_settings: RAGSettings,
    fake_ollama: FakeOllamaServer,
    fake_qdrant: FakeQdrantServer,
):
    agent = _build_agent(rag_settings, fake_ollama, fake_qdrant)
    app = _build_test_app(agent)
    client = TestClient(app)

    # Health check reports all healthy
    h = client.get("/rag/health")
    assert h.status_code == 200
    assert h.json()["status"] == "healthy"

    # 1 & 2 & 3. Upload PDF + DOCX + TXT in multi-file batch
    pdf_bytes = make_pdf_bytes([
        "Employee onboarding setup includes laptop badge and orientation.",
        "Annual paid leave allows 20 vacation days and 10 sick days per year.",
        "Confidential documents follow strict RBAC access control policy.",
    ])
    docx_bytes = make_docx_bytes([
        ("Security Guidelines", "Protect secret files using encryption and rotate password credentials with MFA."),
    ])
    txt_bytes = b"Remote work allows hybrid home office schedules up to three days weekly."

    ingest = client.post(
        "/rag/ingest",
        files=[
            ("files", ("Employee_Policy.pdf", pdf_bytes, "application/pdf")),
            ("files", ("Security_Guidelines.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
            ("files", ("Remote_Work.txt", txt_bytes, "text/plain")),
        ],
        data={"department": "general", "access_level": "internal"},
    )
    assert ingest.status_code == 200
    body = ingest.json()
    assert body["status"] == "success"
    assert body["indexed_count"] == 3
    pdf_doc_id = body["results"][0]["document_id"]

    # Duplicate upload skipped
    dup = client.post(
        "/rag/ingest",
        files=[("files", ("Employee_Policy.pdf", pdf_bytes, "application/pdf"))],
        data={"department": "general", "access_level": "internal"},
    )
    assert dup.json()["results"][0]["status"] == "skipped_duplicate"

    # List documents
    docs_resp = client.get("/rag/documents")
    assert docs_resp.status_code == 200
    assert docs_resp.json()["total_documents"] == 3

    # 4 & 8. Direct query returns grounded answer + exact page citation
    q_leave = client.post("/rag/query", json={"query": "How many annual vacation leave days do employees get?"})
    assert q_leave.status_code == 200
    leave_data = q_leave.json()
    assert leave_data["status"] == "success"
    assert leave_data["retrieved_chunks"] >= 1
    assert any(s["document_name"] == "Employee_Policy.pdf" and s["page_number"] == 2 for s in leave_data["sources"])

    # 5 & 6. Multi-document semantic query using different wording
    q_multi = client.post("/rag/query", json={"query": "How do we protect restricted secret records?"})
    assert q_multi.status_code == 200
    multi_docs = set(q_multi.json()["document_names"])
    assert "Employee_Policy.pdf" in multi_docs
    assert "Security_Guidelines.docx" in multi_docs

    # 7. Unrelated query not in KB returns insufficient_context
    q_miss = client.post("/rag/query", json={"query": "Explain quantum qubit entanglement superposition."})
    assert q_miss.status_code == 200
    assert q_miss.json()["status"] == "insufficient_context"
    assert q_miss.json()["answer"] == INSUFFICIENT_INFO_MESSAGE
    assert q_miss.json()["sources"] == []

    # 9. Delete document and confirm it is no longer retrieved
    del_resp = client.delete(f"/rag/documents/{pdf_doc_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "deleted"

    q_after_del = client.post("/rag/query", json={"query": "How many annual vacation leave days do employees get?"})
    assert q_after_del.status_code == 200
    assert q_after_del.json()["status"] == "insufficient_context"

    # Deleting again returns 404
    assert client.delete(f"/rag/documents/{pdf_doc_id}").status_code == 404


def test_service_unavailable_returns_503_not_mock(
    rag_settings: RAGSettings,
    fake_ollama: FakeOllamaServer,
    fake_qdrant: FakeQdrantServer,
):
    agent = _build_agent(rag_settings, fake_ollama, fake_qdrant)
    client = TestClient(_build_test_app(agent))

    fake_qdrant.fail_mode = "connect"
    r_qd = client.post("/rag/query", json={"query": "access policy"})
    assert r_qd.status_code == 503
    assert "Qdrant" in r_qd.json()["detail"]

    fake_qdrant.fail_mode = None
    fake_ollama.fail_mode = "connect"
    r_ol = client.post("/rag/query", json={"query": "access policy"})
    assert r_ol.status_code == 503
    assert "Ollama" in r_ol.json()["detail"]


def test_api_key_auth_enforced_when_configured(
    fake_ollama: FakeOllamaServer,
    fake_qdrant: FakeQdrantServer,
):
    secured = RAGSettings(
        ollama_url="http://127.0.0.1:11434",
        qdrant_url="http://127.0.0.1:6333",
        qdrant_collection="sec_kb",
        require_auth=True,
        api_key="super-secret-lan-key",
    )
    agent = _build_agent(secured, fake_ollama, fake_qdrant)
    app = FastAPI()
    app.include_router(rag_router)
    app.dependency_overrides[get_rag_agent] = lambda: agent
    from rag_agent.config import get_settings as dep_get_settings
    app.dependency_overrides[dep_get_settings] = lambda: secured
    client = TestClient(app)

    assert client.get("/rag/documents").status_code == 401
    assert client.get("/rag/documents", headers={"X-RAG-API-Key": "wrong"}).status_code == 403
    assert client.get("/rag/documents", headers={"X-RAG-API-Key": "super-secret-lan-key"}).status_code == 200


def test_orchestrator_invokes_rag_agent(
    rag_settings: RAGSettings,
    fake_ollama: FakeOllamaServer,
    fake_qdrant: FakeQdrantServer,
):
    async def run():
        agent = _build_agent(rag_settings, fake_ollama, fake_qdrant)
        await agent.ingest_bytes(
            "Employee_Policy.pdf",
            make_pdf_bytes(["Confidential records require RBAC clearance and security approval."]),
        )

        from common.schemas import QueryResponse
        from nodes.orchestrator import orchestrator

        rag_mock = AsyncMock(
            return_value=QueryResponse(
                request_id="r1",
                node="rag",
                status="success",
                answer="Confidential records require RBAC clearance.\n\nSources:\n- Employee_Policy.pdf, Page 1",
                metadata={"sources": ["Employee_Policy.pdf, Page 1"], "rag_status": "success"},
            )
        )
        with patch("nodes.orchestrator.orchestrator.generate", AsyncMock(return_value="RAG")), \
             patch("nodes.orchestrator.orchestrator.get_registry", return_value={"rag": ["http://127.0.0.1:8003/rag/process"]}), \
             patch("nodes.orchestrator.orchestrator.call_agent", rag_mock):
            resp = await orchestrator.handle(QueryRequest(request_id="req-1", query="What is our access policy?"))

        assert resp.node == "rag"
        assert resp.status == "success"
        assert "Employee_Policy.pdf, Page 1" in resp.metadata["sources"]
        rag_mock.assert_awaited_once()

    asyncio.run(run())
