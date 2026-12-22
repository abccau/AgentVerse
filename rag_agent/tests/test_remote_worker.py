"""Tests for remote RAG worker hosting (Worker 2) and Controller forwarding."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import controller.server as ctrl_server
import run_node
from common.config_loader import load_config
from common.registry import get_service_catalog
from common.schemas import OrchestratorRequest, Plan, PlanStep, QueryResponse
from controller.router import get_rag_worker_origin
from nodes.orchestrator.orchestrator import execute_plan
from rag_agent.agent import RAGAgent
from rag_agent.api.routes import get_rag_agent
from rag_agent.config import RAGSettings, get_settings
from rag_agent.config import RAGSettings
from rag_agent.embeddings.embedding_service import EmbeddingService
from rag_agent.generation.llm_service import LLMService
from rag_agent.tests.conftest import FakeOllamaServer, FakeQdrantServer, make_pdf_bytes
from rag_agent.vector_store.qdrant_client import QdrantVectorStore


def _build_fake_agent(settings: RAGSettings, ollama: FakeOllamaServer, qdrant: FakeQdrantServer) -> RAGAgent:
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


def test_worker_2_mounts_full_rag_router_and_single_rag_process():
    # Use a fresh FastAPI instance so repeated test runs stay isolated
    original_app = run_node.app
    original_registry = dict(run_node.agents_registry)
    original_mounted = run_node._rag_router_mounted
    try:
        run_node.app = FastAPI()
        run_node.agents_registry = {}
        run_node._rag_router_mounted = False

        @run_node.app.get("/health")
        async def _health():
            return {"status": "ok", "agents": list(run_node.agents_registry.keys())}

        role_cfg = load_config("config/roles/worker_2.yaml")
        run_node.mount_role_agents(role_cfg)

        def _flatten_routes(routes, prefix=""):
            found = []
            for r in routes:
                inner_router = getattr(r, "original_router", None) or getattr(r, "router", None)
                nested = getattr(r, "routes", None)
                if nested is None and inner_router is not None:
                    nested = getattr(inner_router, "routes", None)
                if nested is not None:
                    inner_prefix = prefix + (getattr(r, "prefix", "") or "")
                    found.extend(_flatten_routes(nested, inner_prefix))
                else:
                    p = getattr(r, "path", None)
                    if p:
                        found.append((prefix + p, getattr(r, "methods", None) or set()))
            return found

        route_methods = {}
        for path, methods in _flatten_routes(run_node.app.routes):
            route_methods.setdefault(path, []).extend(sorted(m for m in methods if m != "HEAD"))

        # Confirm via flattened route table and OpenAPI schema that /rag/process is registered exactly once
        assert route_methods.get("/rag/process") == ["POST"], (
            f"Expected /rag/process registered exactly once for POST, got {route_methods.get('/rag/process')}"
        )
        openapi_paths = run_node.app.openapi()["paths"]
        assert "post" in openapi_paths.get("/rag/process", {})
        assert "GET" in route_methods.get("/rag/health", [])
        assert "POST" in route_methods.get("/rag/ingest", [])
        assert "POST" in route_methods.get("/rag/query", [])
        assert "GET" in route_methods.get("/rag/documents", [])
        assert "DELETE" in route_methods.get("/rag/documents/{document_id}", [])
        assert "POST" in route_methods.get("/research/process", [])
        assert "POST" in route_methods.get("/web_search/process", [])

        client = TestClient(run_node.app)
        h = client.get("/health")
        assert h.status_code == 200
        assert set(h.json()["agents"]) == {"research", "web_search", "rag"}
    finally:
        run_node.app = original_app
        run_node.agents_registry = original_registry
        run_node._rag_router_mounted = original_mounted


def test_rag_service_in_catalog_and_origin_resolution():
    catalog = get_service_catalog()
    rag_entries = [svc for svc in catalog if svc.id == "rag"]
    assert len(rag_entries) == 1
    desc = rag_entries[0].description.lower()
    assert "knowledge base" in desc or "qdrant" in desc
    assert "web_search" in desc
    assert rag_entries[0].endpoints[0].endswith("/rag/process")

    origin = get_rag_worker_origin()
    assert origin.startswith("http://")
    assert "/rag" not in origin


def test_controller_does_not_mount_rag_agent_locally_and_forwards_all_routes(
    rag_settings: RAGSettings,
    fake_ollama: FakeOllamaServer,
    fake_qdrant: FakeQdrantServer,
    monkeypatch,
):
    # Verify Controller has no /rag/process route mounted directly
    ctrl_paths = {getattr(r, "path", "") for r in ctrl_server.app.routes}
    assert "/rag/process" not in ctrl_paths
    assert "/rag/health" in ctrl_paths
    assert "/rag/ingest" in ctrl_paths
    assert "/rag/query" in ctrl_paths
    assert "/rag/documents" in ctrl_paths
    assert "/rag/documents/{document_id}" in ctrl_paths

    # Build an isolated Worker 2 FastAPI app backed by FakeOllama + FakeQdrant
    original_app = run_node.app
    original_registry = dict(run_node.agents_registry)
    original_mounted = run_node._rag_router_mounted
    try:
        run_node.app = FastAPI()
        run_node.agents_registry = {}
        run_node._rag_router_mounted = False
        run_node.mount_role_agents(load_config("config/roles/worker_2.yaml"))
        worker_app = run_node.app
        agent = _build_fake_agent(rag_settings, fake_ollama, fake_qdrant)
        worker_app.dependency_overrides[get_rag_agent] = lambda: agent
        worker_app.dependency_overrides[get_settings] = lambda: rag_settings

        captured_headers = {}
        real_async_client = httpx.AsyncClient

        class _WorkerTransportClient(real_async_client):
            def __init__(self, *args, **kwargs):
                self._worker_transport = httpx.ASGITransport(app=worker_app)
                super().__init__(*args, **kwargs)

            async def request(self, method, url, **kwargs):
                if str(url).startswith("http://worker2.test:8004"):
                    captured_headers["last"] = dict(kwargs.get("headers") or {})
                    async with real_async_client(transport=self._worker_transport) as wc:
                        return await wc.request(method, url, **kwargs)
                return await super().request(method, url, **kwargs)

        monkeypatch.setattr(ctrl_server, "get_rag_worker_origin", lambda base_dir=None: "http://worker2.test:8004")
        monkeypatch.setattr(ctrl_server.httpx, "AsyncClient", _WorkerTransportClient)
        monkeypatch.setenv("RAG_API_KEY", "server-side-secret")

        client = TestClient(ctrl_server.app)

        # GET /rag/health
        r_health = client.get("/rag/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "healthy", r_health.json()
        assert captured_headers["last"].get("x-rag-api-key") == "server-side-secret"

        # POST /rag/ingest (multipart upload + form fields)
        pdf_bytes = make_pdf_bytes(["Annual leave policy grants 20 vacation days each year."])
        r_ingest = client.post(
            "/rag/ingest",
            files=[("files", ("Leave_Policy.pdf", pdf_bytes, "application/pdf"))],
            data={"department": "hr", "access_level": "internal"},
        )
        assert r_ingest.status_code == 200
        ing_body = r_ingest.json()
        assert ing_body["indexed_count"] == 1
        doc_id = ing_body["results"][0]["document_id"]

        # GET /rag/documents with query param forwarding
        r_list_hr = client.get("/rag/documents?department=hr")
        assert r_list_hr.status_code == 200
        assert r_list_hr.json()["total_documents"] == 1

        r_list_eng = client.get("/rag/documents?department=engineering")
        assert r_list_eng.status_code == 200
        assert r_list_eng.json()["total_documents"] == 0

        # POST /rag/query (JSON + citation preservation)
        r_query = client.post("/rag/query", json={"query": "How many annual vacation leave days?"})
        assert r_query.status_code == 200
        q_body = r_query.json()
        assert q_body["status"] == "success"
        assert any(s["document_name"] == "Leave_Policy.pdf" for s in q_body["sources"])

        # DELETE /rag/documents/{document_id} + 404 passthrough
        r_del = client.delete(f"/rag/documents/{doc_id}")
        assert r_del.status_code == 200
        assert r_del.json()["status"] == "deleted"

        r_del_missing = client.delete(f"/rag/documents/{doc_id}")
        assert r_del_missing.status_code == 404
        assert "not found" in r_del_missing.json()["detail"].lower()

        # Upload limit enforcement (413)
        r_big = client.post(
            "/rag/ingest",
            content=b"x",
            headers={
                "Content-Type": "multipart/form-data; boundary=abc",
                "Content-Length": str(ctrl_server._RAG_MAX_UPLOAD_REQUEST_BYTES + 100),
            },
        )
        assert r_big.status_code == 413
    finally:
        run_node.app = original_app
        run_node.agents_registry = original_registry
        run_node._rag_router_mounted = original_mounted


def test_controller_returns_503_when_worker_offline_and_chat_remains_usable(monkeypatch):
    real_async_client = httpx.AsyncClient

    class _OfflineClient(real_async_client):
        async def request(self, method, url, **kwargs):
            raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(ctrl_server, "get_rag_worker_origin", lambda base_dir=None: "http://10.34.9.48:8004")
    monkeypatch.setattr(ctrl_server.httpx, "AsyncClient", _OfflineClient)

    with TestClient(ctrl_server.app) as client:
        r_health = client.get("/rag/health")
        assert r_health.status_code == 503
        assert r_health.json()["status"] == "unavailable"
        assert "unavailable" in r_health.json()["detail"].lower()

        r_docs = client.get("/rag/documents")
        assert r_docs.status_code == 503

        # Root UI and non-RAG memory health remain usable
        assert client.get("/").status_code == 200
        assert client.get("/api/v1/memory/health").status_code == 200


def test_controller_returns_504_on_worker_timeout(monkeypatch):
    real_async_client = httpx.AsyncClient

    class _TimeoutClient(real_async_client):
        async def request(self, method, url, **kwargs):
            raise httpx.ReadTimeout("Timed out")

    monkeypatch.setattr(ctrl_server, "get_rag_worker_origin", lambda base_dir=None: "http://10.34.9.48:8004")
    monkeypatch.setattr(ctrl_server.httpx, "AsyncClient", _TimeoutClient)

    client = TestClient(ctrl_server.app)
    r_query = client.post("/rag/query", json={"query": "policy question"})
    assert r_query.status_code == 504
    assert r_query.json()["status"] == "unavailable"


def test_orchestrator_dispatches_rag_step_and_preserves_citations():
    async def run():
        plan = Plan(
            request_id="req-rag-1",
            objective="Answer policy question from Knowledge Base",
            steps=[
                PlanStep(
                    id="s1",
                    service="rag",
                    task="What is the vacation policy in Employee_Policy.pdf?",
                    depends_on=[],
                )
            ],
        )
        fake_citation = {
            "document_id": "doc-1",
            "document_name": "Employee_Policy.pdf",
            "page_number": 2,
            "reference_label": "Employee_Policy.pdf, Page 2",
        }
        mock_call = AsyncMock(
            return_value=QueryResponse(
                request_id="req-rag-1",
                node="rag",
                status="success",
                answer="Employees receive 20 vacation days.\n\nSources:\n- Employee_Policy.pdf, Page 2",
                metadata={
                    "rag_status": "success",
                    "sources": ["Employee_Policy.pdf, Page 2"],
                    "citations": [fake_citation],
                },
            )
        )
        resp = await execute_plan(
            OrchestratorRequest(
                request_id="req-rag-1",
                query="What is the vacation policy in Employee_Policy.pdf?",
                plan=plan,
            ),
            registry={"rag": ["http://10.34.9.48:8004/rag/process"]},
            agent_call_fn=mock_call,
            evaluator_fn=AsyncMock(return_value=None),
        )
        assert resp.status == "success"
        assert resp.step_results[0].service == "rag"
        assert resp.step_results[0].endpoint == "http://10.34.9.48:8004/rag/process"
        assert resp.step_results[0].metadata["citations"] == [fake_citation]
        assert "Employee_Policy.pdf, Page 2" in resp.step_results[0].metadata["sources"]

    asyncio.run(run())
