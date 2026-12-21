"""Reusable RAG Agent orchestrating ingestion, embedding, retrieval, and grounded generation."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from common.schemas import QueryRequest, QueryResponse
from conversation_memory.context_builder import format_memory_block
from conversation_memory.integration import extract_memory_fields, rewrite_rag_query_with_history

from .config import RAGSettings, get_settings
from .embeddings.embedding_service import EmbeddingService, EmbeddingServiceError
from .generation.llm_service import LLMService, LLMServiceError
from .generation.prompt_templates import INSUFFICIENT_INFO_MESSAGE
from .ingestion.chunking import chunk_document
from .ingestion.document_loader import (
    DocumentValidationError,
    LoadedDocument,
    load_document_bytes,
    load_document_path,
)
from .ingestion.preprocessing import clean_query
from .ingestion.text_extractor import DocumentExtractionError, extract_segments
from .retrieval.context_builder import BuiltContext, build_context
from .retrieval.retriever import SemanticRetriever
from .security.access_control import AccessContext, fingerprint_text
from .vector_store.base import VectorStore, VectorStoreError
from .vector_store.collection_manager import CollectionManager
from .vector_store.qdrant_client import QdrantVectorStore

logger = logging.getLogger("agentverse.rag.agent")


def _format_answer_with_sources(answer: str, citations: List[Dict[str, Any]]) -> str:
    """Append a structured Sources block when not already included by the model."""
    if not citations:
        return answer
    if "sources:" in answer.lower():
        return answer
    unique_labels: List[str] = []
    for c in citations:
        label = c.get("reference_label", "")
        if label and label not in unique_labels:
            unique_labels.append(label)
    if not unique_labels:
        return answer
    sources_md = "\n".join(f"- {lbl}" for lbl in unique_labels)
    return f"{answer}\n\nSources:\n{sources_md}"


class RAGAgent:
    """End-to-end Knowledge Management agent usable standalone or via AgentVerse orchestration."""

    def __init__(
        self,
        settings: Optional[RAGSettings] = None,
        embedding_service: Optional[EmbeddingService] = None,
        vector_store: Optional[VectorStore] = None,
        llm_service: Optional[LLMService] = None,
    ):
        self.settings = settings or get_settings()
        self.embedding_service = embedding_service or EmbeddingService(
            ollama_url=self.settings.resolved_ollama_url,
            model=self.settings.embedding_model,
            timeout_s=self.settings.ollama_embed_timeout_s,
            batch_size=self.settings.embedding_batch_size,
        )
        self.vector_store = vector_store or QdrantVectorStore(
            url=self.settings.resolved_qdrant_url,
            collection_name=self.settings.qdrant_collection,
            api_key=self.settings.qdrant_api_key,
            timeout_s=self.settings.qdrant_timeout_s,
        )
        self.collection_manager = CollectionManager(
            store=self.vector_store,
            distance=self.settings.qdrant_distance,
        )
        self.retriever = SemanticRetriever(
            embedding_service=self.embedding_service,
            vector_store=self.vector_store,
            default_top_k=self.settings.top_k,
            default_score_threshold=self.settings.score_threshold,
        )
        self.llm_service = llm_service or LLMService(
            ollama_url=self.settings.resolved_ollama_url,
            model=self.settings.llm_model,
            timeout_s=self.settings.ollama_timeout_s,
            temperature=self.settings.llm_temperature,
            max_tokens=self.settings.llm_max_tokens,
        )

    async def ingest_bytes(
        self,
        filename: str,
        content: bytes,
        source: str = "upload",
        organization: Optional[str] = None,
        department: str = "general",
        access_level: Optional[str] = None,
        extra_metadata: Optional[Dict[str, str]] = None,
        replace_existing: bool = False,
        chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Validate, extract, chunk, embed, and store a document in Qdrant."""
        t0 = time.perf_counter()
        org = (organization or self.settings.default_organization).strip()
        lvl = (access_level or self.settings.default_access_level).strip().lower()
        c_size = chunk_size if chunk_size is not None else self.settings.chunk_size
        c_overlap = chunk_overlap if chunk_overlap is not None else self.settings.chunk_overlap

        doc: LoadedDocument = load_document_bytes(
            filename=filename,
            content=content,
            allowed_extensions=self.settings.allowed_extensions,
            max_file_size_bytes=self.settings.max_file_size_bytes,
            source=source,
            organization=org,
            department=department,
            access_level=lvl,
            extra_metadata=extra_metadata,
        )

        # Duplicate detection before spending compute on extraction & embedding
        already_exists = await self.vector_store.document_exists(
            document_id=doc.document_id,
            content_hash=doc.content_hash,
        )
        if already_exists and not replace_existing:
            logger.info("Skipping duplicate document '%s' (id=%s)", doc.document_name, doc.document_id)
            return {
                "document_id": doc.document_id,
                "document_name": doc.document_name,
                "file_type": doc.file_type,
                "status": "skipped_duplicate",
                "chunk_count": 0,
                "pages_extracted": None,
                "message": "Document with identical content is already indexed.",
                "processing_time_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        segments = extract_segments(doc)
        chunks = chunk_document(doc, segments, chunk_size=c_size, chunk_overlap=c_overlap)
        if not chunks:
            raise DocumentExtractionError(f"Document '{doc.document_name}' produced zero indexable chunks.")

        vectors = await self.embedding_service.embed_texts([c.text for c in chunks])
        embedding_dim = len(vectors[0])
        await self.collection_manager.ensure_collection(embedding_dim)

        if already_exists and replace_existing:
            await self.vector_store.delete_by_document_id(doc.document_id, organization=doc.organization)

        points = [
            {
                "id": chunk.point_id,
                "vector": vector,
                "payload": chunk.to_payload(),
            }
            for chunk, vector in zip(chunks, vectors)
        ]
        await self.vector_store.upsert_points(points)

        pages = sorted({s.page_number for s in segments if isinstance(s.page_number, int)})
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        logger.info(
            "Ingested document '%s' (id=%s, type=%s, chunks=%d, dim=%d, %.1fms)",
            doc.document_name,
            doc.document_id,
            doc.file_type,
            len(chunks),
            embedding_dim,
            elapsed_ms,
        )
        return {
            "document_id": doc.document_id,
            "document_name": doc.document_name,
            "file_type": doc.file_type,
            "status": "updated" if (already_exists and replace_existing) else "indexed",
            "chunk_count": len(chunks),
            "embedding_dimension": embedding_dim,
            "pages_extracted": len(pages) if pages else None,
            "organization": doc.organization,
            "department": doc.department,
            "access_level": doc.access_level,
            "uploaded_at": doc.uploaded_at,
            "content_hash": doc.content_hash,
            "processing_time_ms": elapsed_ms,
        }

    async def ingest_path(self, file_path: str, **kwargs: Any) -> Dict[str, Any]:
        """Convenience wrapper to ingest a local file path."""
        doc = load_document_path(
            file_path=file_path,
            allowed_extensions=self.settings.allowed_extensions,
            max_file_size_bytes=self.settings.max_file_size_bytes,
            organization=kwargs.get("organization") or self.settings.default_organization,
            department=kwargs.get("department") or "general",
            access_level=kwargs.get("access_level") or self.settings.default_access_level,
        )
        return await self.ingest_bytes(
            filename=doc.document_name,
            content=doc.content,
            source=doc.source,
            organization=doc.organization,
            department=doc.department,
            access_level=doc.access_level,
            replace_existing=kwargs.get("replace_existing", False),
            chunk_size=kwargs.get("chunk_size"),
            chunk_overlap=kwargs.get("chunk_overlap"),
        )

    async def retrieve_context(
        self,
        query: str,
        top_k: Optional[int] = None,
        score_threshold: Optional[float] = None,
        document_ids: Optional[List[str]] = None,
        access_context: Optional[AccessContext] = None,
    ) -> BuiltContext:
        """Retrieve relevant document chunks and return structured context for other agents."""
        cleaned = clean_query(query)
        if not cleaned:
            raise ValueError("Query cannot be empty.")

        raw_results = await self.retriever.retrieve(
            query=cleaned,
            top_k=top_k,
            score_threshold=score_threshold,
            document_ids=document_ids,
            access_context=access_context,
        )
        return build_context(
            results=raw_results,
            max_results=top_k if top_k is not None else self.settings.top_k,
            max_context_chars=self.settings.max_context_chars,
            dedup_similarity_threshold=self.settings.dedup_similarity_threshold,
        )

    async def query(
        self,
        query: str,
        top_k: Optional[int] = None,
        score_threshold: Optional[float] = None,
        document_ids: Optional[List[str]] = None,
        access_context: Optional[AccessContext] = None,
        generate_answer: bool = True,
        retrieval_query: Optional[str] = None,
        memory_block: str = "",
    ) -> Dict[str, Any]:
        """Full RAG query pipeline: embed -> retrieve -> build context -> grounded LLM generation."""
        t0 = time.perf_counter()
        cleaned = clean_query(query)
        if not cleaned:
            raise ValueError("Query cannot be empty.")

        effective_retrieval_query = clean_query(retrieval_query) if retrieval_query else cleaned
        built = await self.retrieve_context(
            query=effective_retrieval_query,
            top_k=top_k,
            score_threshold=score_threshold,
            document_ids=document_ids,
            access_context=access_context,
        )

        citations_dicts = [c.to_dict() for c in built.citations]
        if not built.citations:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            logger.info("No relevant context found (query_hash=%s, %.1fms)", fingerprint_text(cleaned), elapsed_ms)
            return {
                "query": cleaned,
                "answer": INSUFFICIENT_INFO_MESSAGE,
                "sources": [],
                "context": "",
                "retrieved_chunks": 0,
                "status": "insufficient_context",
                "model": self.settings.llm_model,
                "embedding_model": self.settings.embedding_model,
                "processing_time_ms": elapsed_ms,
            }

        if not generate_answer:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "query": cleaned,
                "answer": "",
                "sources": citations_dicts,
                "context": built.formatted_context,
                "retrieved_chunks": len(built.citations),
                "status": "context_only",
                "model": self.settings.llm_model,
                "embedding_model": self.settings.embedding_model,
                "processing_time_ms": elapsed_ms,
            }

        answer = await self.llm_service.generate_grounded_answer(
            query=cleaned,
            formatted_context=built.formatted_context,
            memory_block=memory_block,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        logger.info(
            "RAG query completed (query_hash=%s, chunks=%d, %.1fms)",
            fingerprint_text(cleaned),
            len(built.citations),
            elapsed_ms,
        )
        return {
            "query": cleaned,
            "answer": answer,
            "sources": citations_dicts,
            "context": built.formatted_context,
            "retrieved_chunks": len(built.citations),
            "status": "success",
            "model": self.settings.llm_model,
            "embedding_model": self.settings.embedding_model,
            "processing_time_ms": elapsed_ms,
        }

    async def list_documents(self, access_context: Optional[AccessContext] = None) -> List[Dict[str, Any]]:
        """List indexed documents visible under access_context."""
        filter_dict = access_context.to_qdrant_filter() if access_context else None
        return await self.vector_store.list_documents(filter_dict=filter_dict)

    async def delete_document(
        self,
        document_id: str,
        access_context: Optional[AccessContext] = None,
    ) -> Dict[str, Any]:
        """Delete a document and all of its chunks from Qdrant within the caller's access scope."""
        filter_dict = (
            access_context.to_qdrant_filter(document_ids=[document_id])
            if access_context
            else None
        )
        org = access_context.organization if access_context else None
        deleted_count = await self.vector_store.delete_by_document_id(
            document_id=document_id,
            organization=org,
            filter_dict=filter_dict,
        )
        return {
            "document_id": document_id,
            "deleted_chunks": deleted_count,
            "status": "deleted" if deleted_count > 0 else "not_found",
        }

    async def health(self) -> Dict[str, Any]:
        """Report connectivity and model availability for Ollama and Qdrant."""
        llm_status = await self.llm_service.check_health()
        embed_status = await self.embedding_service.check_health()
        qdrant_status = await self.vector_store.check_health()

        all_ready = bool(
            llm_status.get("reachable")
            and llm_status.get("model_available")
            and embed_status.get("reachable")
            and embed_status.get("model_available")
            and qdrant_status.get("reachable")
        )
        status_label = "healthy" if all_ready else "degraded"
        return {
            "status": status_label,
            "ollama_llm": llm_status,
            "ollama_embeddings": embed_status,
            "qdrant": qdrant_status,
            "config": self.settings.safe_public_summary(),
        }


async def handle(request: QueryRequest) -> QueryResponse:
    """AgentVerse node handler interface (`rag_agent.agent:handle`)."""
    ctx = request.context or {}
    access_context = AccessContext(
        principal="agentverse_orchestrator",
        organization=str(ctx.get("organization") or get_settings().default_organization),
        departments=[str(d) for d in ctx.get("departments", [])] if isinstance(ctx.get("departments"), list) else [],
        access_level=str(ctx.get("access_level") or get_settings().default_access_level),
        is_service=True,
    )
    doc_ids = ctx.get("document_ids") if isinstance(ctx.get("document_ids"), list) else None
    top_k = int(ctx["top_k"]) if ctx.get("top_k") is not None else None
    score_threshold = float(ctx["score_threshold"]) if ctx.get("score_threshold") is not None else None
    generate_answer = bool(ctx.get("generate_answer", True))

    try:
        mem_history, mem_summary, _ = extract_memory_fields(ctx)
        retrieval_query = await rewrite_rag_query_with_history(request.query, ctx) if mem_history else request.query
        memory_block = format_memory_block(history=mem_history, conversation_summary=mem_summary)
        agent = RAGAgent()
        result = await agent.query(
            query=request.query,
            top_k=top_k,
            score_threshold=score_threshold,
            document_ids=doc_ids,
            access_context=access_context,
            generate_answer=generate_answer,
            retrieval_query=retrieval_query,
            memory_block=memory_block,
        )
        answer_text = _format_answer_with_sources(result["answer"], result["sources"])
        status_val = "success" if result["status"] in ("success", "context_only") else "partial"
        source_labels = list(dict.fromkeys(s["reference_label"] for s in result["sources"] if s.get("reference_label")))
        return QueryResponse(
            request_id=request.request_id,
            node="rag",
            status=status_val,
            answer=answer_text if generate_answer else result["context"],
            metadata={
                "rag_status": result["status"],
                "sources": source_labels,
                "citations": result["sources"],
                "context": result["context"],
                "retrieved_chunks": result["retrieved_chunks"],
                "model": result["model"],
                "embedding_model": result["embedding_model"],
                "processing_time_ms": result["processing_time_ms"],
                "retrieval_query": retrieval_query,
            },
        )
    except (DocumentValidationError, DocumentExtractionError, ValueError) as exc:
        return QueryResponse(
            request_id=request.request_id,
            node="rag",
            status="error",
            answer=str(exc),
            metadata={"error_code": "INVALID_REQUEST"},
        )
    except (EmbeddingServiceError, VectorStoreError, LLMServiceError) as exc:
        return QueryResponse(
            request_id=request.request_id,
            node="rag",
            status="error",
            answer=f"RAG service unavailable: {exc}",
            metadata={"error_code": "SERVICE_UNAVAILABLE", "http_status": exc.status_code},
        )
    except Exception as exc:
        logger.exception("Unhandled error in RAG agent handler")
        return QueryResponse(
            request_id=request.request_id,
            node="rag",
            status="error",
            answer=f"RAG processing failed: {exc}",
            metadata={"error_code": "INTERNAL"},
        )
