"""Pydantic request and response models for RAG API endpoints."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class SourceReference(BaseModel):
    source_index: int
    document_id: str
    document_name: str
    file_type: str = ""
    page_number: Optional[int] = None
    section: Optional[str] = None
    chunk_id: str
    chunk_index: int = 0
    score: float
    snippet: str = ""
    reference_label: str


class RAGQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000, description="Natural-language question")
    top_k: Optional[int] = Field(default=None, ge=1, le=50)
    score_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    document_ids: Optional[List[str]] = Field(default=None, description="Optional document ID filter")
    generate_answer: bool = Field(default=True, description="Set false to return retrieved context only")


class RAGQueryResponse(BaseModel):
    query: str
    answer: str
    sources: List[SourceReference] = Field(default_factory=list)
    document_names: List[str] = Field(default_factory=list)
    retrieved_chunks: int = 0
    context: Optional[str] = None
    status: Literal["success", "insufficient_context", "context_only"]
    model: str
    embedding_model: str
    processing_time_ms: float


class IngestFileResult(BaseModel):
    document_id: Optional[str] = None
    document_name: str
    file_type: Optional[str] = None
    status: Literal["indexed", "updated", "skipped_duplicate", "error"]
    chunk_count: int = 0
    embedding_dimension: Optional[int] = None
    pages_extracted: Optional[int] = None
    organization: Optional[str] = None
    department: Optional[str] = None
    access_level: Optional[str] = None
    uploaded_at: Optional[str] = None
    content_hash: Optional[str] = None
    message: Optional[str] = None
    error: Optional[str] = None
    processing_time_ms: Optional[float] = None


class IngestResponse(BaseModel):
    status: Literal["success", "partial", "error"]
    total_files: int
    indexed_count: int
    skipped_count: int
    error_count: int
    results: List[IngestFileResult]


class DocumentSummary(BaseModel):
    document_id: str
    document_name: str
    file_type: str = ""
    source: str = ""
    uploaded_at: str = ""
    organization: str = "default"
    department: str = "general"
    access_level: str = "internal"
    content_hash: str = ""
    chunk_count: int = 0
    page_count: Optional[int] = None
    pages: List[int] = Field(default_factory=list)


class DocumentListResponse(BaseModel):
    status: str = "ok"
    total_documents: int
    documents: List[DocumentSummary]


class DeleteDocumentResponse(BaseModel):
    document_id: str
    deleted_chunks: int
    status: Literal["deleted", "not_found"]


class RAGHealthResponse(BaseModel):
    status: Literal["healthy", "degraded"]
    ollama_llm: Dict[str, Any]
    ollama_embeddings: Dict[str, Any]
    qdrant: Dict[str, Any]
    config: Dict[str, Any]
