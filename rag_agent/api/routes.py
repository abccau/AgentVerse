"""FastAPI REST endpoints for AgentVerse RAG Agent."""

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status

from common.schemas import QueryRequest, QueryResponse

from ..agent import RAGAgent, handle as rag_node_handle
from ..config import RAGSettings, get_settings
from ..embeddings.embedding_service import EmbeddingServiceError
from ..generation.llm_service import LLMServiceError
from ..ingestion.document_loader import DocumentValidationError
from ..ingestion.text_extractor import DocumentExtractionError
from ..security.access_control import AccessContext, verify_api_key
from ..vector_store.base import VectorStoreError
from .schemas import (
    DeleteDocumentResponse,
    DocumentListResponse,
    DocumentSummary,
    IngestFileResult,
    IngestResponse,
    RAGHealthResponse,
    RAGQueryRequest,
    RAGQueryResponse,
    SourceReference,
)

logger = logging.getLogger("agentverse.rag.api")

router = APIRouter(prefix="/rag", tags=["RAG Knowledge Management"])


def get_rag_agent(settings: RAGSettings = Depends(get_settings)) -> RAGAgent:
    """Dependency factory returning a configured RAGAgent instance."""
    return RAGAgent(settings=settings)


@router.get("/health", response_model=RAGHealthResponse)
async def rag_health(agent: RAGAgent = Depends(get_rag_agent)) -> RAGHealthResponse:
    """Check Ollama LLM, Ollama embedding model, and Qdrant connectivity."""
    report = await agent.health()
    return RAGHealthResponse(**report)


@router.post("/ingest", response_model=IngestResponse)
async def ingest_documents(
    files: List[UploadFile] = File(..., description="One or more PDF, DOCX, TXT, MD, or CSV files"),
    department: str = Form(default="general"),
    access_level: Optional[str] = Form(default=None),
    organization: Optional[str] = Form(default=None),
    replace_existing: bool = Form(default=False),
    chunk_size: Optional[int] = Form(default=None),
    chunk_overlap: Optional[int] = Form(default=None),
    access: AccessContext = Depends(verify_api_key),
    agent: RAGAgent = Depends(get_rag_agent),
) -> IngestResponse:
    """Upload, validate, extract, chunk, embed, and store organizational documents in Qdrant."""
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files provided.")
    if len(files) > agent.settings.max_batch_files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Batch exceeds maximum allowed {agent.settings.max_batch_files} files.",
        )

    effective_org = (organization or access.organization or agent.settings.default_organization).strip()
    effective_level = (access_level or agent.settings.default_access_level).strip().lower()
    if chunk_size is not None and chunk_size < 100:
        raise HTTPException(status_code=400, detail="chunk_size must be at least 100.")
    if chunk_overlap is not None and chunk_overlap < 0:
        raise HTTPException(status_code=400, detail="chunk_overlap must be >= 0.")
    if chunk_size is not None and chunk_overlap is not None and chunk_overlap >= chunk_size:
        raise HTTPException(status_code=400, detail="chunk_overlap must be smaller than chunk_size.")

    results: List[IngestFileResult] = []
    indexed_count = 0
    skipped_count = 0
    error_count = 0

    for upload in files:
        fname = upload.filename or "unnamed"
        try:
            content = await upload.read()
            outcome = await agent.ingest_bytes(
                filename=fname,
                content=content,
                source=fname,
                organization=effective_org,
                department=department,
                access_level=effective_level,
                replace_existing=replace_existing,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            results.append(IngestFileResult(**outcome))
            if outcome["status"] in ("indexed", "updated"):
                indexed_count += 1
            elif outcome["status"] == "skipped_duplicate":
                skipped_count += 1
        except (DocumentValidationError, DocumentExtractionError, ValueError) as exc:
            error_count += 1
            results.append(IngestFileResult(document_name=fname, status="error", error=str(exc)))
        except (EmbeddingServiceError, VectorStoreError) as exc:
            error_count += 1
            logger.error("Backend error while ingesting '%s': %s", fname, exc)
            results.append(IngestFileResult(document_name=fname, status="error", error=str(exc)))
        except Exception as exc:
            error_count += 1
            logger.exception("Unexpected error ingesting '%s'", fname)
            results.append(IngestFileResult(document_name=fname, status="error", error=f"Internal error: {exc}"))
        finally:
            await upload.close()

    if error_count == 0:
        overall = "success"
    elif indexed_count > 0 or skipped_count > 0:
        overall = "partial"
    else:
        overall = "error"

    return IngestResponse(
        status=overall,
        total_files=len(files),
        indexed_count=indexed_count,
        skipped_count=skipped_count,
        error_count=error_count,
        results=results,
    )


@router.post("/query", response_model=RAGQueryResponse)
async def query_knowledge_base(
    payload: RAGQueryRequest,
    access: AccessContext = Depends(verify_api_key),
    agent: RAGAgent = Depends(get_rag_agent),
) -> RAGQueryResponse:
    """Retrieve relevant chunks from Qdrant and generate a context-grounded answer."""
    try:
        res = await agent.query(
            query=payload.query,
            top_k=payload.top_k,
            score_threshold=payload.score_threshold,
            document_ids=payload.document_ids,
            access_context=access,
            generate_answer=payload.generate_answer,
        )
        sources = [SourceReference(**s) for s in res["sources"]]
        doc_names = list(dict.fromkeys(s.document_name for s in sources))
        return RAGQueryResponse(
            query=res["query"],
            answer=res["answer"],
            sources=sources,
            document_names=doc_names,
            retrieved_chunks=res["retrieved_chunks"],
            context=res["context"],
            status=res["status"],
            model=res["model"],
            embedding_model=res["embedding_model"],
            processing_time_ms=res["processing_time_ms"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (EmbeddingServiceError, VectorStoreError, LLMServiceError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unhandled error during RAG query")
        raise HTTPException(status_code=500, detail=f"RAG query failed: {exc}") from exc


@router.get("/documents", response_model=DocumentListResponse)
async def list_documents(
    department: Optional[str] = Query(default=None),
    access: AccessContext = Depends(verify_api_key),
    agent: RAGAgent = Depends(get_rag_agent),
) -> DocumentListResponse:
    """List indexed documents accessible to the caller."""
    scoped_access = access
    if department:
        scoped_access = AccessContext(
            principal=access.principal,
            organization=access.organization,
            departments=[department.strip().lower()],
            access_level=access.access_level,
            is_service=access.is_service,
        )
    try:
        docs = await agent.list_documents(access_context=scoped_access)
        return DocumentListResponse(
            status="ok",
            total_documents=len(docs),
            documents=[DocumentSummary(**d) for d in docs],
        )
    except VectorStoreError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.delete("/documents/{document_id}", response_model=DeleteDocumentResponse)
async def delete_document(
    document_id: str,
    access: AccessContext = Depends(verify_api_key),
    agent: RAGAgent = Depends(get_rag_agent),
) -> DeleteDocumentResponse:
    """Delete a document and all of its associated chunks from Qdrant."""
    if not document_id or not document_id.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="document_id is required.")
    try:
        outcome = await agent.delete_document(document_id=document_id.strip(), access_context=access)
        if outcome["status"] == "not_found":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document '{document_id}' was not found.",
            )
        return DeleteDocumentResponse(**outcome)
    except HTTPException:
        raise
    except VectorStoreError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/process", response_model=QueryResponse)
async def process_node_request(
    request: QueryRequest,
    access: AccessContext = Depends(verify_api_key),
) -> QueryResponse:
    """AgentVerse inter-node handler endpoint matching `/<agent>/process`."""
    ctx = dict(request.context or {})
    ctx.setdefault("organization", access.organization)
    ctx.setdefault("access_level", access.access_level)
    if access.departments and "departments" not in ctx:
        ctx["departments"] = access.departments
    merged_req = QueryRequest(
        request_id=request.request_id,
        query=request.query,
        session_id=request.session_id,
        context=ctx,
    )
    return await rag_node_handle(merged_req)
