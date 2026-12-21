"""Tests for Qdrant collection management, semantic retrieval, dedup, and citations."""

from __future__ import annotations

import asyncio
import pytest

from rag_agent.embeddings.embedding_service import EmbeddingService
from rag_agent.retrieval.context_builder import build_context
from rag_agent.retrieval.retriever import SemanticRetriever
from rag_agent.security.access_control import AccessContext
from rag_agent.tests.conftest import FakeOllamaServer, FakeQdrantServer
from rag_agent.vector_store.base import SearchResult, VectorStoreError
from rag_agent.vector_store.collection_manager import CollectionManager
from rag_agent.vector_store.qdrant_client import QdrantVectorStore


def test_collection_manager_creates_and_enforces_dimension(fake_qdrant: FakeQdrantServer):
    async def run():
        store = QdrantVectorStore("http://127.0.0.1:6333", "kb_test", transport=fake_qdrant.transport)
        mgr = CollectionManager(store, distance="Cosine")

        res = await mgr.ensure_collection(16)
        assert res["created"] is True
        assert res["vector_size"] == 16

        res2 = await mgr.ensure_collection(16)
        assert res2["created"] is False

        with pytest.raises(VectorStoreError, match="dimension mismatch"):
            await mgr.ensure_collection(768)

    asyncio.run(run())


def test_semantic_retrieval_and_access_filter(
    fake_ollama: FakeOllamaServer,
    fake_qdrant: FakeQdrantServer,
):
    async def run():
        emb = EmbeddingService("http://127.0.0.1:11434", transport=fake_ollama.transport)
        store = QdrantVectorStore("http://127.0.0.1:6333", "kb_test", transport=fake_qdrant.transport)
        mgr = CollectionManager(store)
        await mgr.ensure_collection(16)

        vecs = await emb.embed_texts([
            "All confidential documents require RBAC clearance and approval.",
            "Annual paid leave allows 20 vacation days per employee.",
        ])
        await store.upsert_points([
            {
                "id": "p1",
                "vector": vecs[0],
                "payload": {
                    "chunk_id": "c1",
                    "document_id": "doc_sec",
                    "document_name": "Security.pdf",
                    "file_type": "pdf",
                    "page_number": 4,
                    "text": "All confidential documents require RBAC clearance and approval.",
                    "organization": "acme",
                    "department": "security",
                    "access_level": "confidential",
                },
            },
            {
                "id": "p2",
                "vector": vecs[1],
                "payload": {
                    "chunk_id": "c2",
                    "document_id": "doc_hr",
                    "document_name": "HR_Leave.docx",
                    "file_type": "docx",
                    "section": "Leave Policy",
                    "text": "Annual paid leave allows 20 vacation days per employee.",
                    "organization": "acme",
                    "department": "hr",
                    "access_level": "internal",
                },
            },
        ])

        retriever = SemanticRetriever(emb, store, default_top_k=5, default_score_threshold=0.35)

        hits = await retriever.retrieve(
            "How do we protect secret files?",
            access_context=AccessContext(organization="acme", access_level="confidential"),
        )
        assert hits and hits[0].payload["document_name"] == "Security.pdf"

        restricted_hits = await retriever.retrieve(
            "How do we protect secret files?",
            access_context=AccessContext(organization="acme", access_level="internal"),
        )
        assert all(h.payload["document_id"] != "doc_sec" for h in restricted_hits)

    asyncio.run(run())


def test_context_builder_deduplicates_and_formats_citations():
    results = [
        SearchResult(
            point_id="1",
            score=0.92,
            text="Confidential records require role-based access control and manager approval.",
            payload={"chunk_id": "c1", "document_id": "d1", "document_name": "Policy.pdf", "file_type": "pdf", "page_number": 4, "chunk_index": 0},
        ),
        SearchResult(
            point_id="2",
            score=0.89,
            text="Confidential records require role-based access control and manager approval.",
            payload={"chunk_id": "c2", "document_id": "d1", "document_name": "Policy.pdf", "file_type": "pdf", "page_number": 4, "chunk_index": 1},
        ),
        SearchResult(
            point_id="3",
            score=0.77,
            text="Security audits run quarterly for all production servers.",
            payload={"chunk_id": "c3", "document_id": "d2", "document_name": "Security.docx", "file_type": "docx", "section": "Audits", "chunk_index": 0},
        ),
    ]
    built = build_context(results, max_results=5)
    assert len(built.citations) == 2
    assert built.citations[0].reference_label == "Policy.pdf, Page 4"
    assert built.citations[1].reference_label == "Security.docx, Audits"
    assert built.citations[1].page_number is None  # Never fabricate page numbers
    assert "[Source 1] Policy.pdf, Page 4" in built.formatted_context
